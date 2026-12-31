# -*- coding: utf-8 -*-
"""
Comprehensive automated tests for FlowCue v1.8.0 Antigravity CLI 8-step automation pipeline:
  1. 4-column intake parsing & import (`<编号>-<管理员>-待分析-<YYYY-MM-DD>`)
  2. Atomic project rename + path rebasing + MCP tools (32 total)
  3. Cross-process InterProcessFileLock stress test (4 concurrent Python subprocesses)
  4. Reference video downloader classification & real FFmpeg verification
  5. agy_config persistence, concurrency clamping (1..5), stream-json & models parsing
  6. AgyRunnerManager concurrency ceiling, per-project mutex, cancel & retry
  7. All 7 AI stage prompt builders (Steps 2 ~ 8)
  8. Offscreen GUI dialogs (AgyConfigDialog, GptFourColImportDialog, GptIntakeEditDialog) + live agy probe
"""
from __future__ import annotations

import json
import os
import subprocess
import sys
import tempfile
import threading
import time
from pathlib import Path

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from PyQt6.QtWidgets import QApplication

from models.agy_config import (
    AGY_CONFIG_VERSION,
    DEFAULT_STAGE_TIMEOUT_SEC,
    MAX_CONCURRENCY,
    MIN_CONCURRENCY,
    get_agy_config_path,
    load_agy_config,
    normalize_agy_config,
    resolve_agy_binary,
    save_agy_config,
)
from models.gpt_image_model import (
    GPT_STAGE_ASSETS,
    GPT_STAGE_KEYFRAMES,
    GptImageModel,
    PROJECT_INTAKE_FILENAME,
    build_four_col_project_name,
)
from services.agy_runner import (
    AgyRunnerManager,
    is_print_timeout_error,
    parse_agy_mcp_list_output,
    parse_agy_models_output,
    parse_stream_json_line,
    probe_agy_environment,
)
from services.agy_stage_prompts import (
    STAGE_ANALYZE_AND_ASSETS,
    STAGE_DISTILL_ATLAS_CARD,
    STAGE_EDIT_AND_MERGE_VIDEO,
    STAGE_GENERATE_KEYFRAMES,
    STAGE_META,
    STAGE_PLAN_STORY_VIDEOS,
    STAGE_REWORK_ASSETS,
    STAGE_REWORK_KEYFRAMES,
    STAGE_REWORK_STORY_VIDEOS,
    build_stage_prompt,
)
from services.ffmpeg_helper import FFmpegHelper
from services.mcp_core import FlowCueMCPCore
from services.ref_video_downloader import classify_ref_url, download_reference_video, extract_gdrive_file_id
from views.agy_config_dialog import AgyConfigDialog
from views.gpt_four_col_import_dialog import GptFourColImportDialog, GptIntakeEditDialog


def _make_tiny_mp4(path: Path) -> bool:
    ffmpeg_bin = FFmpegHelper.get_ffmpeg_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    cmd = [
        ffmpeg_bin, "-y",
        "-f", "lavfi", "-i", "color=c=blue:s=320x568:d=1.2:r=24",
        "-f", "lavfi", "-i", "sine=frequency=440:duration=1.2",
        "-c:v", "libx264", "-preset", "ultrafast", "-pix_fmt", "yuv420p",
        "-c:a", "aac", "-shortest",
        str(path),
    ]
    res = subprocess.run(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=30)
    return res.returncode == 0 and path.is_file() and path.stat().st_size > 4096


def test_1_four_col_intake_and_atomic_rename():
    with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmp:
        data_dir = Path(tmp) / "data"
        root_dir = Path(tmp) / "gpt_root"
        data_dir.mkdir(parents=True)
        root_dir.mkdir(parents=True)

        gm = GptImageModel(data_dir)
        gm.set_projects_root_dir(root_dir)

        tsv_text = (
            "编号\t管理员\t参考视频链接\t老板备注\n"
            "T000033\t慕辰\thttps://www.instagram.com/reel/ABC123/\t改成西班牙农妇豪宅反转\n"
            "T000034\t小夏\thttps://www.facebook.com/watch/?v=999\t保持快节奏悬念\n"
        )
        rows = GptImageModel.parse_four_col_intake_text(tsv_text)
        assert len(rows) == 2
        assert rows[0]["task_code"] == "T000033"
        assert rows[0]["manager"] == "慕辰"
        assert rows[0]["ref_url"].startswith("https://www.instagram.com/")
        assert "西班牙" in rows[0]["boss_note"]

        created = gm.import_four_col_projects(rows, import_date="2026-12-07")
        assert len(created) == 2
        p0 = created[0]["project_name"]
        assert p0 == "T000033-慕辰-待分析-2026-12-07"
        p0_dir = root_dir / p0
        assert (p0_dir / PROJECT_INTAKE_FILENAME).is_file()
        assert (p0_dir / "01_剧本与分镜").is_dir()
        assert (p0_dir / "02_资产库_Batch1").is_dir()

        # Add a task & review note before rename to verify full rebasing
        ref_img = p0_dir / "02_资产库_Batch1" / "B1_C1.png"
        ref_img.write_bytes(b"\x89PNG\r\n\x1a\n" + b"0" * 64)
        gm.add_tasks(
            [{
                "name": "B2_KF01",
                "prompt": "test prompt",
                "images": [str(ref_img)],
                "output_dir": str(p0_dir / "03_剧情关键帧_Batch2"),
            }],
            default_project_name=p0,
            default_stage=GPT_STAGE_KEYFRAMES,
        )
        gm.set_project_story_marked(p0, True, note="test mark")

        # Rename via MCP core using short_title (date YYYY-MM-DD)
        core = FlowCueMCPCore(data_dir, notify_ui=False)
        intake_res = core.get_project_intake(project_name=p0)
        assert intake_res["ok"] is True
        assert intake_res["intake"]["task_code"] == "T000033"

        ren = core.rename_gpt_project(
            old_project_name=p0,
            short_title="碎蛋农妇豪宅圣像",
            date_str="2026-12-07",
        )
        new_name = ren["new_project_name"]
        assert new_name == "T000033-慕辰-碎蛋农妇豪宅圣像-2026-12-07"
        assert not p0_dir.exists()
        new_dir = root_dir / new_name
        assert new_dir.is_dir()
        assert (new_dir / "02_资产库_Batch1" / "B1_C1.png").is_file()

        # Reload model and verify every reference was rebased
        gm2 = GptImageModel(data_dir)
        assert new_name in gm2.registered_projects
        assert p0 not in gm2.registered_projects
        assert gm2.is_project_story_marked(new_name) is True
        assert gm2.is_project_story_marked(p0) is False
        rebased_task = next(t for t in gm2.tasks if t["name"] == "B2_KF01")
        assert rebased_task["project_name"] == new_name
        assert new_name in rebased_task["output_dir"]
        assert new_name in rebased_task["images"][0]
        new_intake = gm2.load_project_intake(new_name)
        assert new_intake["analyzed"] is True
        assert new_intake["short_title"] == "碎蛋农妇豪宅圣像"
        assert new_intake["renamed_from"] == p0

    print("PASS - Test 1: 4-column intake import, YYYY-MM-DD naming & atomic project rename")


def test_2_cross_process_file_lock_stress():
    with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmp:
        data_dir = Path(tmp) / "data"
        root_dir = Path(tmp) / "gpt_root"
        data_dir.mkdir(parents=True)
        root_dir.mkdir(parents=True)

        gm = GptImageModel(data_dir)
        gm.set_projects_root_dir(root_dir)

        worker_code = (
            "import sys\n"
            f"sys.path.insert(0, {str(ROOT)!r})\n"
            "from models.gpt_image_model import GptImageModel\n"
            "idx = int(sys.argv[1])\n"
            "gm = GptImageModel(sys.argv[2])\n"
            "for k in range(3):\n"
            "    gm.add_tasks([{'name': f'P{idx}_T{k}', 'prompt': f'prompt {idx}-{k}'}], "
            "default_project_name=f'Proj_{idx}', default_stage='assets')\n"
        )
        worker_script = Path(tmp) / "mp_worker.py"
        worker_script.write_text(worker_code, encoding="utf-8")

        procs = [
            subprocess.Popen([sys.executable, str(worker_script), str(i), str(data_dir)])
            for i in range(4)
        ]
        for p in procs:
            assert p.wait(timeout=30) == 0

        gm_final = GptImageModel(data_dir)
        names = {t["name"] for t in gm_final.tasks}
        expected = {f"P{i}_T{k}" for i in range(4) for k in range(3)}
        assert names == expected, f"Lost concurrent writes! Missing: {expected - names}"
        assert len(gm_final.tasks) == 12

    print("PASS - Test 2: 4-process concurrent InterProcessFileLock stress test (12/12 tasks intact)")


def test_3_ref_video_downloader_routing_and_ffmpeg():
    assert classify_ref_url("https://www.facebook.com/reel/123456") == "social"
    assert classify_ref_url("https://fb.watch/abc/") == "social"
    assert classify_ref_url("https://www.instagram.com/reel/Cxyz/") == "social"
    assert classify_ref_url("https://www.tiktok.com/@user/video/12345") == "social"
    assert classify_ref_url("https://drive.google.com/file/d/1AbCdEfGhIj/view?usp=sharing") == "gdrive"
    assert extract_gdrive_file_id("https://drive.google.com/file/d/1AbCdEfGhIj/view") == "1AbCdEfGhIj"
    assert classify_ref_url("https://cdn.example.com/clip.mp4") == "direct_media"
    assert classify_ref_url(r"C:\Videos\sample.mp4") == "local"
    assert classify_ref_url("") == "empty"

    with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmp:
        src_vid = Path(tmp) / "source_clip.mp4"
        assert _make_tiny_mp4(src_vid), "FFmpeg failed to create synthetic test video"

        data_dir = Path(tmp) / "data"
        root_dir = Path(tmp) / "gpt_root"
        data_dir.mkdir(parents=True)
        root_dir.mkdir(parents=True)
        gm = GptImageModel(data_dir)
        gm.set_projects_root_dir(root_dir)
        created = gm.import_four_col_projects(
            [{"task_code": "T900", "manager": "测试", "ref_url": str(src_vid), "boss_note": "本地测试"}],
            import_date="2026-12-07",
        )
        pname = created[0]["project_name"]

        # Download via MCP core (local route + FFmpeg/OpenCV verification)
        core = FlowCueMCPCore(data_dir, notify_ui=False)
        dl1 = core.download_ref_video(project_name=pname)
        assert dl1["ok"] is True, f"download failed: {dl1}"
        assert dl1["reused"] is False
        assert Path(dl1["video_path"]).is_file()
        assert dl1["duration"] > 0.5

        # Second call without force should reuse cleanly
        dl2 = download_reference_video(str(src_vid), Path(dl1["video_path"]).parent, force=False)
        assert dl2["ok"] is True and dl2["reused"] is True

        # Intake updated with ref_video_path
        intake = gm.load_project_intake(pname)
        assert Path(intake["ref_video_path"]).resolve() == Path(dl1["video_path"]).resolve()

    print("PASS - Test 3: Reference video routing, FFmpeg/OpenCV verification & MCP download")


def test_4_config_clamping_and_parsers():
    with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmp:
        cfg = normalize_agy_config({"max_concurrency": 99, "stage_timeout_sec": 10})
        assert cfg["max_concurrency"] == MAX_CONCURRENCY == 5
        assert cfg["stage_timeout_sec"] == 120
        assert DEFAULT_STAGE_TIMEOUT_SEC == 0
        cfg_default = normalize_agy_config({})
        assert cfg_default["stage_timeout_sec"] == 0 and cfg_default["version"] == AGY_CONFIG_VERSION == 3
        cfg_zero = normalize_agy_config({"stage_timeout_sec": 0})
        assert cfg_zero["stage_timeout_sec"] == 0

        # Legacy v1.8.0 persisted config with stage_timeout_sec=1200 (20m0s) MUST auto-migrate to 0 (unlimited)!
        leg_dir = Path(tmp) / "legacy_cfg"
        leg_dir.mkdir(parents=True)
        get_agy_config_path(leg_dir).write_text(
            json.dumps({"version": 1, "model": "gemini-4-neon-high", "max_concurrency": 2, "stage_timeout_sec": 1200}),
            encoding="utf-8",
        )
        migrated = load_agy_config(leg_dir)
        assert migrated["stage_timeout_sec"] == 0, f"Expected legacy 1200s migrated to 0, got {migrated}"
        assert migrated["version"] == AGY_CONFIG_VERSION
        persisted_raw = json.loads(get_agy_config_path(leg_dir).read_text(encoding="utf-8"))
        assert persisted_raw["version"] == AGY_CONFIG_VERSION and persisted_raw["stage_timeout_sec"] == 0

        # Explicit non-default timeout in v1 (e.g. 3600) or explicit 1200 in v2 is preserved
        assert normalize_agy_config({"version": 1, "stage_timeout_sec": 3600})["stage_timeout_sec"] == 3600
        assert normalize_agy_config({"version": 2, "stage_timeout_sec": 1200})["stage_timeout_sec"] == 1200

        # print_timeout detection & retry_job auto-resume conversation_id propagation
        assert is_print_timeout_error("print timeout after 20m0s with the turn still in progress; the response is partial")
        assert is_print_timeout_error("", ['AGY_ERROR: {"reason":"print_timeout","status":"DEADLINE_EXCEEDED"}'])
        assert not is_print_timeout_error("network error 502")
        resume_seen: list[str] = []

        def _retry_resume_hook(job, _is_cancel, _log):
            resume_seen.append(str((job.get("context") or {}).get("resume_conversation_id") or ""))
            if len(resume_seen) == 1:
                return False, "", "print timeout after 20m0s with the turn still in progress"
            return True, "resumed ok", ""

        mgr_r = AgyRunnerManager(leg_dir, runner_hook=_retry_resume_hook)
        j_fail = mgr_r.submit_stage(STAGE_GENERATE_KEYFRAMES, "ProjTimeoutResume")
        deadline_r = time.time() + 5.0
        while time.time() < deadline_r and mgr_r.get_job(j_fail["job_id"])["status"] not in ("done", "failed"):
            time.sleep(0.02)
        with mgr_r._lock:
            mgr_r._jobs[j_fail["job_id"]]["conversation_id"] = "conv-abc-999"
        j_resumed = mgr_r.retry_job(j_fail["job_id"])
        assert j_resumed is not None
        deadline_r2 = time.time() + 5.0
        while time.time() < deadline_r2 and mgr_r.get_job(j_resumed["job_id"])["status"] not in ("done", "failed"):
            time.sleep(0.02)
        assert resume_seen == ["", "conv-abc-999"], f"Expected retry_job to auto-attach resume_conversation_id, got {resume_seen}"
        assert mgr_r.get_job(j_resumed["job_id"])["status"] == "done"

        # Test manifest_path bulk import & idempotency in add_gpt_image_tasks
        m_data_dir = Path(tmp) / "mdata"
        m_root = Path(tmp) / "mroot"
        m_data_dir.mkdir(parents=True)
        m_root.mkdir(parents=True)
        core_m = FlowCueMCPCore(m_data_dir, notify_ui=False)
        core_m.set_gpt_image_settings(projects_root_dir=str(m_root))
        mf_json = m_root / "ProjM" / "04_FlowCue任务单" / "flowcue_gpt_batch2_keyframes.json"
        mf_json.parent.mkdir(parents=True, exist_ok=True)
        mf_json.write_text(json.dumps({
            "project_name": "ProjM",
            "tasks": [
                {"task_id": f"B2_SEG01_KF{i:02d}", "prompt": f"kf prompt {i}", "aspect_ratio": "9:16", "reference_images": [f"C:/ref/{i}.png"]}
                for i in range(1, 26)
            ],
        }, ensure_ascii=False), encoding="utf-8")
        # Push partial 10 first, then full 25 via manifest_path -> must keep 25 total without duplicates
        r_part = core_m.add_gpt_image_tasks(
            project_name="ProjM",
            stage="keyframes",
            tasks=[{"name": f"B2_SEG01_KF{i:02d}", "prompt": f"kf prompt {i}", "size": "9:16"} for i in range(1, 11)],
        )
        assert r_part["total"] == 10
        r_full = core_m.add_gpt_image_tasks(project_name="ProjM", stage="keyframes", manifest_path=str(mf_json))
        assert r_full["ok"] is True and r_full["added"] == 25 and r_full["total"] == 25
        listed_m = core_m.list_gpt_image_tasks(project_name="ProjM", stage="keyframes")
        assert listed_m["filtered"] == 25
        assert listed_m["tasks"][0]["output_filename"] == "01"
        assert listed_m["tasks"][24]["output_filename"] == "25"
        assert listed_m["tasks"][0]["images"] == ["C:/ref/1.png"]

        cfg_low = normalize_agy_config({"max_concurrency": 0})
        assert cfg_low["max_concurrency"] == MIN_CONCURRENCY == 1

        saved = save_agy_config(tmp, {"model": "gemini-4-neon-high", "max_concurrency": 3})
        loaded = load_agy_config(tmp)
        assert saved == loaded
        assert loaded["model"] == "gemini-4-neon-high"
        assert loaded["max_concurrency"] == 3

    # Test real agy 1.5.25 output parsing
    models_out = (
        "Fetching available models...\n"
        "gemini-4-neon-high\tGemini 4 Neon (High)\n"
        "claude-sonnet-5-5-high\tClaude Sonnet 5.5 (High)\n"
    )
    models = parse_agy_models_output(models_out)
    assert len(models) == 2
    assert models[0]["id"] == "gemini-4-neon-high"
    assert models[1]["label"] == "Claude Sonnet 5.5 (High)"

    mcp_out = (
        "NAME     TYPE   STATUS   COMMAND/URL\n"
        "flowcue  stdio  enabled  C:\\Users\\TestUser\\AppData\\Local\\Programs\\FlowCue\\FlowCue-MCP.exe\n"
    )
    srvs = parse_agy_mcp_list_output(mcp_out)
    assert len(srvs) == 1 and srvs[0]["name"] == "flowcue" and srvs[0]["status"] == "enabled"

    ev_init = parse_stream_json_line('{"event":"init","conversation_id":"cid-123","init":{"model":"x"}}')
    assert ev_init and ev_init["kind"] == "init" and ev_init["conversation_id"] == "cid-123"
    ev_step = parse_stream_json_line('{"event":"step_update","step_update":{"step_type":"agent_response","text_delta":"OK"}}')
    assert ev_step and ev_step["kind"] == "step_update" and "OK" in ev_step["summary"]
    ev_res = parse_stream_json_line('{"event":"result","result":{"status":"SUCCESS","response":"DONE","duration_seconds":3.5}}')
    assert ev_res and ev_res["kind"] == "result" and ev_res["status"] == "SUCCESS"

    print("PASS - Test 4: agy_config clamping (1..5), models/MCP/stream-json parsers")


def test_5_runner_concurrency_mutex_cancel_retry():
    with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmp:
        save_agy_config(tmp, {"max_concurrency": 2, "model": "gemini-4-carbon-medium"})

        state_lock = threading.Lock()
        active_now = 0
        peak_active = 0
        active_by_proj: dict[str, int] = {}
        proj_overlap_detected = False
        ran_jobs: list[str] = []

        def mock_hook(job, is_cancelled_cb, log_cb):
            nonlocal active_now, peak_active, proj_overlap_detected
            pname = job["project_name"]
            with state_lock:
                active_now += 1
                peak_active = max(peak_active, active_now)
                active_by_proj[pname] = active_by_proj.get(pname, 0) + 1
                if active_by_proj[pname] > 1:
                    proj_overlap_detected = True
            log_cb(f"running {pname}/{job['stage']}")
            # Sleep briefly so concurrency overlap is measurable
            for _ in range(12):
                if is_cancelled_cb():
                    with state_lock:
                        active_now -= 1
                        active_by_proj[pname] -= 1
                    return False, "", "cancelled"
                time.sleep(0.03)
            with state_lock:
                active_now -= 1
                active_by_proj[pname] -= 1
                ran_jobs.append(job["job_id"])
            return True, f"ok:{pname}", ""

        mgr = AgyRunnerManager(tmp, runner_hook=mock_hook)
        # Submit 2 jobs on ProjA (must stay strictly serial!) + 1 on ProjB + 1 on ProjC
        j1 = mgr.submit_stage(STAGE_ANALYZE_AND_ASSETS, "ProjA", project_dir=str(Path(tmp) / "ProjA"))
        j2 = mgr.submit_stage(STAGE_REWORK_ASSETS, "ProjA", project_dir=str(Path(tmp) / "ProjA"))
        j3 = mgr.submit_stage(STAGE_ANALYZE_AND_ASSETS, "ProjB", project_dir=str(Path(tmp) / "ProjB"))
        j4 = mgr.submit_stage(STAGE_ANALYZE_AND_ASSETS, "ProjC", project_dir=str(Path(tmp) / "ProjC"))

        deadline = time.monotonic() + 10.0
        while time.monotonic() < deadline:
            r, q = mgr.get_counts()
            if r == 0 and q == 0 and len(ran_jobs) == 4:
                break
            time.sleep(0.03)

        assert len(ran_jobs) == 4, f"Expected 4 completed jobs, got {len(ran_jobs)}"
        assert peak_active == 2, f"Expected peak concurrency == 2, got {peak_active}"
        assert proj_overlap_detected is False, "Same-project jobs ran concurrently!"
        assert all(mgr.get_job(j["job_id"])["status"] == "done" for j in (j1, j2, j3, j4))

        # Test cancel & retry
        j_cancel = mgr.submit_stage(STAGE_GENERATE_KEYFRAMES, "ProjD", project_dir=str(Path(tmp) / "ProjD"))
        time.sleep(0.05)
        assert mgr.cancel_job(j_cancel["job_id"]) is True
        time.sleep(0.2)
        assert mgr.get_job(j_cancel["job_id"])["status"] in ("cancelled", "failed")

        j_retry = mgr.retry_job(j_cancel["job_id"])
        assert j_retry is not None and j_retry["job_id"] != j_cancel["job_id"]
        deadline2 = time.monotonic() + 5.0
        while time.monotonic() < deadline2:
            if mgr.get_job(j_retry["job_id"])["status"] == "done":
                break
            time.sleep(0.03)
        assert mgr.get_job(j_retry["job_id"])["status"] == "done"
        mgr.stop_all()

    print("PASS - Test 5: AgyRunnerManager concurrency ceiling (2), per-project mutex, cancel & retry")


def test_6_all_seven_stage_prompts():
    ctx = {
        "project_name": "T000033-慕辰-待分析-2026-12-07",
        "project_dir": r"C:\Users\TestUser\Videos\G生图\T000033-慕辰-待分析-2026-12-07",
        "projects_root_dir": r"C:\Users\TestUser\Videos\G生图",
        "story_root_dir": r"C:\Users\TestUser\Videos\RunningHub\RunningHub故事项目",
        "story_project_dir": r"C:\Users\TestUser\Videos\RunningHub\RunningHub故事项目\T000033-慕辰-碎蛋农妇-2026-12-07",
        "today_date": "2026-12-07",
        "intake": {
            "task_code": "T000033",
            "manager": "慕辰",
            "ref_url": "https://www.tiktok.com/@demo/video/123",
            "boss_note": "西班牙老人逆袭故事",
            "ref_video_path": r"C:\tmp\ref_video.mp4",
        },
    }
    expected_tokens = {
        STAGE_ANALYZE_AND_ASSETS: ["flowcue_rename_gpt_project", "flowcue_add_gpt_image_tasks", "2026-12-07", "西班牙老人逆袭故事"],
        STAGE_REWORK_ASSETS: ["flowcue_get_gpt_image_review_notes", "flowcue_rework_gpt_image_tasks"],
        STAGE_GENERATE_KEYFRAMES: ["角色固定外貌与全身服色档案卡.md", "validate_flowcue_gpt_manifest.py", "flowcue_add_gpt_image_tasks"],
        STAGE_REWORK_KEYFRAMES: ["flowcue_get_gpt_image_review_notes", "flowcue_rework_gpt_image_tasks"],
        STAGE_PLAN_STORY_VIDEOS: ["flowcue_prepare_story_project", "VIDEO_FRAMES", "Minimax H3-RH Enhanced", "防缩水检查_v2.py"],
        STAGE_REWORK_STORY_VIDEOS: ["flowcue_get_story_review_notes", "image-generator", "videos/返修/"],
        STAGE_EDIT_AND_MERGE_VIDEO: ["flowcue_get_story_review_notes", "flowcue_submit_story_edit_plan", "flowcue_get_story_edit_job"],
        STAGE_DISTILL_ATLAS_CARD: ["flowcue_save_atlas_card", "flowcue_list_atlas_index"],
    }
    assert set(expected_tokens.keys()) == set(STAGE_META.keys())
    for stage, toks in expected_tokens.items():
        txt = build_stage_prompt(stage, ctx)
        for tok in toks:
            assert tok in txt, f"Stage {stage} prompt missing token: {tok}"

    print("PASS - Test 6: All 7 AI stage prompts (Steps 2 ~ 8) verified")


def test_7_gui_dialogs_and_live_agy_probe(app):
    with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmp:
        mgr = AgyRunnerManager(tmp)
        dlg_cfg = AgyConfigDialog(mgr)
        assert dlg_cfg.spn_concurrency.minimum() == 1
        assert dlg_cfg.spn_concurrency.maximum() == 5
        dlg_cfg.spn_concurrency.setValue(3)
        dlg_cfg._save_settings()
        assert mgr.max_concurrency() == 3
        dlg_cfg.close()

        dlg_imp = GptFourColImportDialog(import_date="2026-12-07")
        dlg_imp.txt_raw.setPlainText("T101\t慕辰\thttps://www.instagram.com/reel/abc\t改成暖色")
        rows = dlg_imp.collect_rows()
        assert len(rows) == 1
        assert dlg_imp.tbl.item(0, dlg_imp.COL_PREVIEW).text() == "T101-慕辰-待分析-2026-12-07"
        assert rows[0]["boss_note"] == "改成暖色"
        dlg_imp.close()

        dlg_edit = GptIntakeEditDialog("T101-慕辰-待分析-2026-12-07", rows[0])
        dlg_edit.txt_note.setPlainText("新备注")
        dlg_edit._on_save()
        assert dlg_edit.result_intake["boss_note"] == "新备注"
        dlg_edit.close()

    # Live agy CLI probe if installed on this machine
    agy_bin = resolve_agy_binary("")
    if agy_bin:
        res = probe_agy_environment({"agy_cli_path": agy_bin})
        assert res["ok"] is True, f"Live agy probe failed: {res}"
        assert res["flowcue_mcp_registered"] is True
        assert len(res["models"]) >= 1
        print(f"PASS - Test 7: GUI dialogs & live agy v{res['version']} probe ({len(res['models'])} models, MCP registered)")
    else:
        print("PASS - Test 7: GUI dialogs verified (agy not on PATH)")


def test_8_multi_select_queue_and_badges(app):
    """Verifies 10-item queue with max_concurrency=3, dedup, and live GPT/Story status badges & filters."""
    from models.config_manager import ConfigManager
    from services.plugin_server import PluginServer
    from views.gpt_image_tab import GptImageTabWidget
    from views.story_video_tab import StoryVideoTabWidget
    from PyQt6.QtCore import Qt

    with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmp:
        data_dir = Path(tmp) / "data"
        gpt_root = Path(tmp) / "gpt_root"
        story_root = Path(tmp) / "story_root"
        data_dir.mkdir(parents=True)
        gpt_root.mkdir(parents=True)
        story_root.mkdir(parents=True)

        save_agy_config(data_dir, {"max_concurrency": 3, "model": "gemini-4-carbon-medium"})

        release_evt = threading.Event()
        lock = threading.Lock()
        running_now = 0
        peak_running = 0
        completed = []

        def hold_hook(job, is_cancelled_cb, log_cb):
            nonlocal running_now, peak_running
            with lock:
                running_now += 1
                peak_running = max(peak_running, running_now)
            # Hold until test inspects live running/queued badges
            for _ in range(150):
                if release_evt.is_set() or is_cancelled_cb():
                    break
                time.sleep(0.02)
            with lock:
                running_now -= 1
                if not is_cancelled_cb():
                    completed.append(job["job_id"])
            return (not is_cancelled_cb()), "done", ""

        mgr = AgyRunnerManager(data_dir, runner_hook=hold_hook)
        cm = ConfigManager(data_dir)
        cm.story_root_dir = str(story_root)
        cm.save()
        ps = PluginServer(port=0)
        gpt_tab = None
        story_tab = None
        try:
            # 1) Create 5 GPT projects (2 with images, 3 without)
            gpt_tab = GptImageTabWidget(ps, cm, main_window=None, agy_runner=mgr)
            gpt_tab.model.set_projects_root_dir(gpt_root)
            for i in range(1, 6):
                pname = f"T0{i}-测试-项目{i}-2026-12-07"
                gpt_tab.model.create_project(pname)
                if i <= 2:
                    img_f = gpt_root / pname / "02_资产库_Batch1" / "B1_C1.png"
                    img_f.write_bytes(b"\x89PNG\r\n\x1a\n" + b"0" * 128)
            gpt_tab.refresh_all()

            # Check 4 GPT projects and batch-enqueue Step 4 (keyframes)
            gpt_tab._checked_projects = {f"T0{i}-测试-项目{i}-2026-12-07" for i in range(1, 5)}
            gpt_tab._submit_ai_stage(STAGE_GENERATE_KEYFRAMES, allow_checked_batch=True)
            time.sleep(0.12)

            # Duplicate enqueue of same stage on T01 must be deduplicated cleanly
            dup = mgr.submit_stage(
                STAGE_GENERATE_KEYFRAMES,
                "T01-测试-项目1-2026-12-07",
                project_dir=str(gpt_root / "T01-测试-项目1-2026-12-07"),
            )
            assert dup.get("already_queued") is True

            gpt_tab.refresh_projects_list(force_story_refresh=False)
            texts = [gpt_tab.list_projects.item(i).text() for i in range(gpt_tab.list_projects.count())]
            assert any("🤖AI执行中" in t for t in texts), f"Missing running AI badge: {texts}"
            assert any("⏳AI排队#" in t for t in texts), f"Missing queued AI badge: {texts}"
            assert any("🖼️" in t for t in texts), f"Missing has-image badge: {texts}"
            assert any("⚪无图" in t for t in texts), f"Missing no-image badge: {texts}"

            # Test GPT filters: ai_busy, has_images, no_images
            gpt_tab._project_filter = "ai_busy"
            gpt_tab.refresh_projects_list()
            assert gpt_tab.list_projects.count() == 4
            gpt_tab._project_filter = "has_images"
            gpt_tab.refresh_projects_list()
            assert gpt_tab.list_projects.count() == 2
            gpt_tab._project_filter = "no_images"
            gpt_tab.refresh_projects_list()
            assert gpt_tab.list_projects.count() == 3

            # 2) Create 6 Story projects:
            #    S1: has videos + merged final video
            #    S2: has all videos, no merged yet
            #    S3..S6: no videos yet (enqueue all 6 into AI merge -> total queue = 10 items, 3 running, 7 queued!)
            sample_mp4 = Path(tmp) / "tiny.mp4"
            assert _make_tiny_mp4(sample_mp4)
            for i in range(1, 7):
                sp = story_root / f"0{i}_故事项目{i}"
                (sp / "01_SEG01_15s").mkdir(parents=True, exist_ok=True)
                (sp / "01_SEG01_15s" / "01_SEG01_15s.txt").write_text("prompt", encoding="utf-8")
                (sp / "videos").mkdir(parents=True, exist_ok=True)
                if i <= 2:
                    (sp / "videos" / "01_SEG01_15s.mp4").write_bytes(sample_mp4.read_bytes())
                if i == 1:
                    (sp / "merged").mkdir(parents=True, exist_ok=True)
                    (sp / "merged" / f"01_故事项目1_AI精剪成片.mp4").write_bytes(sample_mp4.read_bytes())

            story_tab = StoryVideoTabWidget(ps, cm, main_window=None, agy_runner=mgr)
            story_tab.txt_root_dir.setText(str(story_root))
            story_tab.reload_story_projects(from_watcher=False)

            # Verify initial badges before queueing AI merge
            s_texts_before = [story_tab.list_projects.item(i).text() for i in range(story_tab.list_projects.count())]
            assert any("🏆已出成片" in t for t in s_texts_before), f"Missing merged badge: {s_texts_before}"
            assert any("✅全视频(1/1)" in t for t in s_texts_before), f"Missing full-video badge: {s_texts_before}"
            assert any("⚪无视频(0/1)" in t for t in s_texts_before), f"Missing no-video badge: {s_texts_before}"

            # Check all 6 story projects and batch-enqueue Step 8 (AI merge) -> total queue = 4 + 6 = 10
            story_tab._set_all_checked(True)
            story_tab.on_trigger_story_ai_stage(STAGE_EDIT_AND_MERGE_VIDEO)
            time.sleep(0.12)

            r_cnt, q_cnt = mgr.get_counts()
            assert r_cnt == 3 and q_cnt == 7, f"Expected 3 running + 7 queued (10 total), got {r_cnt} running + {q_cnt} queued"
            assert peak_running == 3

            story_tab._refresh_story_project_badges()
            s_texts_queued = [story_tab.list_projects.item(i).text() for i in range(story_tab.list_projects.count())]
            assert all("⏳排队AI合并#" in t for t in s_texts_queued), f"Expected queued AI merge badges: {s_texts_queued}"

            # Test story filters
            story_tab._story_filter_mode = "has_merged"
            story_tab._rebuild_story_project_list()
            assert story_tab.list_projects.count() == 1
            story_tab._story_filter_mode = "no_video"
            story_tab._rebuild_story_project_list()
            assert story_tab.list_projects.count() == 4
            story_tab._story_filter_mode = "ai_busy"
            story_tab._rebuild_story_project_list()
            assert story_tab.list_projects.count() == 6

            # Release all 10 jobs and confirm all 10 finish with peak concurrency == 3
            release_evt.set()
            deadline = time.monotonic() + 10.0
            while time.monotonic() < deadline:
                r2, q2 = mgr.get_counts()
                if r2 == 0 and q2 == 0 and len(completed) == 10:
                    break
                time.sleep(0.03)
            assert len(completed) == 10, f"Expected 10 completed jobs, got {len(completed)}"
            assert peak_running == 3, f"Expected peak concurrency 3, got {peak_running}"
        finally:
            release_evt.set()
            mgr.stop_all()
            if gpt_tab is not None:
                gpt_tab.close()
            if story_tab is not None:
                story_tab.cleanup()
                story_tab.close()
            app.processEvents()

    print("PASS - Test 8: 10-item queue (max_concurrency=3), dedup, multi-select batch enqueue & live GPT/Story badges")


def test_9_task_code_dedup_and_4col_anti_duplicate(app):
    """v1.9.5: Prevent duplicate '-2' 4-col shells, renamed-project re-imports, and duplicate task-code AI queue runs."""
    from models.gpt_image_model import GptImageModel
    from services.agy_runner import AgyRunnerManager
    from services.agy_stage_prompts import STAGE_ANALYZE_AND_ASSETS, STAGE_REWORK_ASSETS

    with tempfile.TemporaryDirectory() as tmp:
        ws = Path(tmp) / "ws"
        gpt_root = Path(tmp) / "gpt_root"
        ws.mkdir()
        gpt_root.mkdir()

        # 1) 4-col import deduplicates within same batch, against existing '待分析', AND against AI-renamed folders!
        gm = GptImageModel(ws)
        gm.set_projects_root_dir(gpt_root)
        batch1 = gm.import_four_col_projects(
            [
                {"task_code": "T000055", "manager": "安沐晨", "ref_url": "https://fb.com/reel/55", "boss_note": "备注A"},
                {"task_code": "T000055", "manager": "安沐晨", "ref_url": "https://fb.com/reel/55", "boss_note": "重复行"},
                {"task_code": "T000036", "manager": "慕辰", "ref_url": "https://fb.com/reel/36", "boss_note": "备注B"},
            ],
            import_date="2026-12-07",
        )
        assert len(batch1) == 2, f"Expected 2 unique projects created, got {len(batch1)}"
        assert len(gm.last_four_col_skipped) == 1 and gm.last_four_col_skipped[0]["task_code"] == "T000055"

        # Simulate AI Step 2 renaming T000055 -> 善意赠鸡逆袭经
        gm.rename_project(batch1[0]["project_name"], short_title="善意赠鸡逆袭经", date_str="2026-12-07")

        # Re-importing the whole spreadsheet containing T000055 (renamed!), T000036 (still 待分析), + new T000099
        batch2 = gm.import_four_col_projects(
            [
                {"task_code": "T000055", "manager": "安沐晨", "ref_url": "https://fb.com/reel/55", "boss_note": "再次粘贴"},
                {"task_code": "T000036", "manager": "慕辰", "ref_url": "https://fb.com/reel/36", "boss_note": "再次粘贴"},
                {"task_code": "T000099", "manager": "小新", "ref_url": "https://fb.com/reel/99", "boss_note": "新任务"},
            ],
            import_date="2026-12-07",
        )
        assert len(batch2) == 1 and batch2[0]["project_name"].startswith("T000099-"), f"Only T000099 should be created, got {batch2}"
        assert len(gm.last_four_col_skipped) == 2
        skipped_codes = {s["task_code"] for s in gm.last_four_col_skipped}
        assert skipped_codes == {"T000055", "T000036"}, f"Expected T000055 & T000036 skipped, got {skipped_codes}"

        # 2) AgyRunnerManager: same task_code deduplication & same-code concurrency mutex across different folder names
        release_evt = threading.Event()
        running_t055 = 0
        peak_t055 = 0
        lock = threading.Lock()

        def _hook(job, is_cancelled, log_cb):
            nonlocal running_t055, peak_t055
            if job.get("task_code") == "T000055":
                with lock:
                    running_t055 += 1
                    peak_t055 = max(peak_t055, running_t055)
            try:
                release_evt.wait(timeout=4.0)
                if job.get("stage") == STAGE_ANALYZE_AND_ASSETS and "待分析" in job.get("project_name", ""):
                    mgr.handle_project_renamed(
                        job["project_name"],
                        "T000055-安沐晨-善意赠鸡逆袭经-2026-12-07",
                        str(gpt_root / "T000055-安沐晨-善意赠鸡逆袭经-2026-12-07"),
                    )
                return True, "ok", ""
            finally:
                if job.get("task_code") == "T000055":
                    with lock:
                        running_t055 -= 1

        mgr = AgyRunnerManager(ws, runner_hook=_hook)
        mgr.update_config({"max_concurrency": 3})
        try:
            j1 = mgr.submit_stage(
                STAGE_ANALYZE_AND_ASSETS,
                "T000055-安沐晨-待分析-2026-12-07",
                project_dir=str(gpt_root / "T000055-安沐晨-待分析-2026-12-07"),
            )
            assert not j1.get("already_queued")
            time.sleep(0.08)

            # Submitting a '-2' duplicate shell for the SAME T000055 MUST be blocked as already_queued!
            j_dup_shell = mgr.submit_stage(
                STAGE_ANALYZE_AND_ASSETS,
                "T000055-安沐晨-待分析-2026-12-07-2",
                project_dir=str(gpt_root / "T000055-安沐晨-待分析-2026-12-07-2"),
            )
            assert j_dup_shell.get("already_queued") is True, "Duplicate '-2' shell with same task_code MUST be deduplicated!"

            # Even a DIFFERENT stage on T000055 (renamed folder) MUST wait (same-code mutex -> peak_t055 == 1!)
            j_other_stage = mgr.submit_stage(
                STAGE_REWORK_ASSETS,
                "T000055-安沐晨-善意赠鸡逆袭经-2026-12-07",
                project_dir=str(gpt_root / "T000055-安沐晨-善意赠鸡逆袭经-2026-12-07"),
            )
            assert not j_other_stage.get("already_queued")
            time.sleep(0.08)
            assert peak_t055 == 1, f"Two jobs on same task_code T000055 ran concurrently! peak={peak_t055}"

            # Release -> both finish sequentially
            release_evt.set()
            deadline = time.monotonic() + 5.0
            while time.monotonic() < deadline:
                r, q = mgr.get_counts()
                if r == 0 and q == 0:
                    break
                time.sleep(0.03)
            assert peak_t055 == 1

            # After Step 2 completed for T000055, submitting Step 2 again for ANY T000055 folder name MUST be skipped as already_done!
            j_after_done = mgr.submit_stage(
                STAGE_ANALYZE_AND_ASSETS,
                "T000055-安沐晨-待分析-2026-12-07",
                project_dir=str(gpt_root / "T000055-安沐晨-待分析-2026-12-07"),
            )
            assert j_after_done.get("already_queued") is True
            assert j_after_done.get("already_done") is True

            # Even after clearing finished history rows from the monitor table, T000055 Step 2 stays protected!
            cleared = mgr.clear_finished_jobs()
            assert cleared == 2 and len(mgr.list_jobs()) == 0
            j_after_clear = mgr.submit_stage(
                STAGE_ANALYZE_AND_ASSETS,
                "T000055-安沐晨-待分析-2026-12-07-3",
                project_dir=str(gpt_root / "T000055-安沐晨-待分析-2026-12-07-3"),
            )
            assert j_after_clear.get("already_done") is True
        finally:
            release_evt.set()
            mgr.stop_all()

    print("PASS - Test 9: 4-col task_code dedup (incl. renamed), AI queue task_code dedup/mutex & clear_finished_jobs")


def test_10_windows_lockfree_rename_and_step2_inplace_resume(app):
    """v1.9.6: Verify project_dir is NOT locked by log_fh during Step 2 (so live rename succeeds on Windows!)
    and re-running Step 2 on an unrenamed '待分析' project with existing assets enters in-place continuation mode."""
    from models.gpt_image_model import GptImageModel
    from services.agy_runner import AgyRunnerManager
    from services.agy_stage_prompts import (
        STAGE_ANALYZE_AND_ASSETS,
        build_stage_prompt,
        inspect_step2_existing_artifacts,
    )

    with tempfile.TemporaryDirectory() as tmp:
        ws = Path(tmp) / "ws"
        gpt_root = Path(tmp) / "gpt_root"
        ws.mkdir()
        gpt_root.mkdir()

        gm = GptImageModel(ws)
        gm.set_projects_root_dir(gpt_root)
        created = gm.import_four_col_projects(
            [{"task_code": "T000072", "manager": "依依ES", "ref_url": "https://fb.com/reel/72", "boss_note": "备注72"}],
            import_date="2026-12-07",
        )
        old_name = created[0]["project_name"]
        old_dir = Path(created[0]["project_dir"])
        assert "待分析" in old_name

        # Simulate partial progress already on disk (ref_video + blueprint + script + 13 Batch 1 assets), still named 待分析!
        (old_dir / "01_剧本与分镜" / "ref_video.mp4").write_bytes(b"FAKE_VIDEO_DATA" * 2048)
        (old_dir / "01_剧本与分镜" / "ref_shots_blueprint.json").write_text(
            json.dumps({"shots": [{"id": 1}, {"id": 2}, {"id": 3}]}), encoding="utf-8"
        )
        (old_dir / "01_剧本与分镜" / "01_完整剧本与双引擎节拍表.md").write_text("# 完整剧本\n" + "内容" * 120, encoding="utf-8")
        (old_dir / "04_FlowCue任务单" / "flowcue_gpt_batch1_assets.json").write_text(
            json.dumps({"tasks": [{"name": f"B1_A{i}"} for i in range(13)]}), encoding="utf-8"
        )

        # 1) Verify inspect_step2_existing_artifacts & incremental continuation prompt
        art = inspect_step2_existing_artifacts(str(old_dir), existing_assets_count=13)
        assert art["has_any_progress"] is True
        assert art["has_ref_video"] is True and art["blueprint_shots"] == 3
        assert art["has_script_md"] is True and art["manifest_tasks"] == 13 and art["assets_in_flowcue"] == 13
        prompt = build_stage_prompt(
            STAGE_ANALYZE_AND_ASSETS,
            {
                "project_name": old_name,
                "project_dir": str(old_dir),
                "projects_root_dir": str(gpt_root),
                "existing_assets_count": 13,
                "intake": gm.load_project_intake(old_name),
            },
        )
        assert "原项目增量续补模式" in prompt
        assert "严禁重新下载" in prompt
        assert "严禁重复推送" in prompt
        assert "flowcue_rename_gpt_project" in prompt

        # 2) Verify live directory rename succeeds WHILE AgyRunnerManager job & log_fh are actively open!
        rename_ok = {"done": False, "new_dir": "", "err": ""}

        def _live_rename_hook(job, is_cancelled, log_cb):
            log_cb("正在执行实时重命名测试（此时 log_fh 处于打开写入状态）...")
            try:
                res = gm.rename_project(old_name, short_title="暖心重逢记", date_str="2026-12-07")
                mgr.handle_project_renamed(old_name, res["new_project_name"], res["new_project_dir"])
                rename_ok["done"] = True
                rename_ok["new_dir"] = res["new_project_dir"]
                return True, "renamed ok", ""
            except Exception as exc:
                rename_ok["err"] = str(exc)
                return False, "", str(exc)

        mgr = AgyRunnerManager(ws, runner_hook=_live_rename_hook)
        try:
            mgr.submit_stage(
                STAGE_ANALYZE_AND_ASSETS,
                old_name,
                project_dir=str(old_dir),
                context={"projects_root_dir": str(gpt_root), "existing_assets_count": 13},
            )
            deadline = time.monotonic() + 5.0
            while time.monotonic() < deadline:
                r, q = mgr.get_counts()
                if r == 0 and q == 0:
                    break
                time.sleep(0.03)
            assert rename_ok["done"] is True, f"Live rename inside running job failed (Windows lock bug!): {rename_ok['err']}"
            assert not old_dir.exists(), "Old '待分析' dir must be atomically renamed with zero leftover shell!"
            new_dir_p = Path(rename_ok["new_dir"])
            assert new_dir_p.is_dir() and "暖心重逢记" in new_dir_p.name
            # Finished log should also be archived cleanly into the post-rename folder!
            archived_logs = list((new_dir_p / "01_剧本与分镜" / "agy_logs").glob("*.log"))
            assert len(archived_logs) >= 1, "Finished job log should be archived into renamed project's agy_logs/"
        finally:
            mgr.stop_all()

    print("PASS - Test 10: Windows lock-free live rename during Step 2 & in-place incremental continuation prompt")


def test_11_v198_zero_code_agy_installer_ai_prompt_and_login_ui(app: QApplication):
    """v1.9.8: Zero-threshold Antigravity CLI onboarding:
    1) build_agy_assistant_setup_prompt embeds official install cmd + exact local FlowCue-MCP command.
    2) probe_agy_environment returns needs_install=True + friendly non-technical guidance when agy missing.
    3) install_agy_cli_windows runs PowerShell with -ExecutionPolicy Bypass, TLS 1.2 & proxy env vars.
    4) Both AgyConfigDialog & UnifiedSettingsDialog expose all 4 zero-code buttons and copy prompt cleanly
       (using mocked clipboard so the user's real OS clipboard is never modified!).
    """
    from unittest.mock import patch
    from PyQt6.QtWidgets import QApplication as _QApp, QMessageBox
    from services import agy_runner as ar
    from views.agy_config_dialog import AgyConfigDialog
    from views.unified_settings_dialog import UnifiedSettingsDialog

    with tempfile.TemporaryDirectory() as tmp:
        ws = Path(tmp) / "ws_v198"
        ws.mkdir()

        # 1) Assistant prompt includes exact data_dir + install cmd + mcp add/enable + models verify
        p_txt = ar.build_agy_assistant_setup_prompt(str(ws))
        assert ar.AGY_INSTALL_PS_COMMAND in p_txt
        assert "agy mcp add --type stdio flowcue --" in p_txt
        assert "agy mcp enable flowcue" in p_txt
        assert str(ws) in p_txt
        assert "agy models" in p_txt

        # 2) Probe returns needs_install=True when binary not found
        with patch.object(ar, "resolve_agy_binary", return_value=""):
            res = ar.probe_agy_environment({})
            assert res["ok"] is False
            assert res["needs_install"] is True
            assert "一键自动安装" in res["error"] and "复制发给 Antigravity" in res["error"]

        # 3) install_agy_cli_windows invokes PowerShell with Bypass + proxy env & resolves binary
        captured_popen = {}

        class _FakeStdout:
            def __init__(self):
                self._lines = ["Downloading agy...\n", "Installed successfully\n", ""]
            def readline(self):
                return self._lines.pop(0) if self._lines else ""

        class _FakeProc:
            def __init__(self, cmd, **kwargs):
                captured_popen["cmd"] = list(cmd)
                captured_popen["env"] = dict(kwargs.get("env") or {})
                self.stdout = _FakeStdout()
            def poll(self):
                return 0
            def wait(self, timeout=None):
                return 0

        progress_msgs = []
        with patch.object(ar, "_download_verified_agy_installer_script", return_value=(True, "Write-Output 'ok'\n", "")), \
             patch.object(ar.subprocess, "Popen", side_effect=_FakeProc), \
             patch.object(ar, "resolve_agy_binary", return_value=r"C:\Users\Test\AppData\Local\agy\bin\agy.exe"):
            ok, agy_bin, msg = ar.install_agy_cli_windows(
                proxy="http://127.0.0.1:7890",
                progress_cb=progress_msgs.append,
            )
            assert ok is True and agy_bin.endswith("agy.exe"), (ok, agy_bin, msg)
            assert "-ExecutionPolicy" in captured_popen["cmd"] and "Bypass" in captured_popen["cmd"]
            assert "-File" in captured_popen["cmd"]
            assert captured_popen["env"].get("HTTPS_PROXY") == "http://127.0.0.1:7890"
            assert any("Downloading" in m for m in progress_msgs)

        # 4) UI verification in AgyConfigDialog & UnifiedSettingsDialog (with isolated fake clipboard!)
        class _FakeClipboard:
            def __init__(self):
                self.value = ""
            def setText(self, s):
                self.value = str(s or "")

        fake_cb = _FakeClipboard()
        mgr = ar.AgyRunnerManager(ws)
        with patch.object(_QApp, "clipboard", return_value=fake_cb), \
             patch.object(QMessageBox, "information", return_value=QMessageBox.StandardButton.Ok):
            dlg1 = AgyConfigDialog(mgr)
            try:
                assert dlg1.btn_install_agy is not None
                assert dlg1.btn_copy_ai_setup is not None
                assert dlg1.btn_login_agy is not None
                assert dlg1.btn_copy_install_cmd is not None
                dlg1._copy_ai_setup_prompt()
                assert ar.AGY_INSTALL_PS_COMMAND in fake_cb.value
                assert str(ws) in fake_cb.value
                dlg1._copy_raw_install_cmd()
                assert fake_cb.value == ar.AGY_INSTALL_PS_COMMAND
            finally:
                dlg1.close()

            from PyQt6.QtWidgets import QWidget as _QW

            class _StubMW(_QW):
                def __init__(self):
                    super().__init__()
                    self.config_manager = None
                    self.agy_runner = mgr
                    self.gpt_image_tab = None
                    self.story_video_tab = None
                    self.active_workspace = None

            stub_mw = _StubMW()
            dlg2 = UnifiedSettingsDialog(stub_mw)
            try:
                assert dlg2.btn_install_agy is not None
                assert dlg2.btn_copy_ai_setup is not None
                assert dlg2.btn_login_agy is not None
                assert dlg2.btn_copy_install_cmd is not None
                fake_cb.value = ""
                dlg2._copy_ai_setup_prompt()
                assert ar.AGY_INSTALL_PS_COMMAND in fake_cb.value
                assert str(ws) in fake_cb.value
            finally:
                dlg2.close()
        mgr.stop_all()

    print("PASS - Test 11: v1.9.8 zero-code agy auto-installer, Antigravity AI setup prompt & login UI")


def test_12_v199_submit_ai_keyframes_with_nonempty_asset_tasks(app: QApplication):
    """v1.9.9 regression: clicking 'AI写关键帧' when model.tasks already has Batch 1 asset tasks
    must NOT raise NameError('sanitize_project_folder_name') and must enqueue STAGE_GENERATE_KEYFRAMES cleanly."""
    from models.config_manager import ConfigManager
    from models.gpt_image_model import GPT_STAGE_ASSETS
    from services.agy_runner import AgyRunnerManager
    from services.agy_stage_prompts import STAGE_GENERATE_KEYFRAMES
    from views.gpt_image_tab import GptImageTabWidget

    with tempfile.TemporaryDirectory() as tmp:
        d = Path(tmp)
        ws = d / "ws_v199"
        gpt_root = d / "gpt_root_v199"
        ws.mkdir()
        gpt_root.mkdir()

        cm = ConfigManager(ws)
        submitted_jobs: list[dict] = []

        def _hook(job, is_cancelled, log_cb):
            submitted_jobs.append(dict(job))
            return True, "ok", ""

        mgr = AgyRunnerManager(ws, runner_hook=_hook)
        tab = GptImageTabWidget(plugin_server=None, config_manager=cm, agy_runner=mgr)
        try:
            tab.model.set_projects_root_dir(gpt_root)
            proj = "T000056-安沐晨-墨西哥微服金蛋恩报-2026-12-07"
            tab.model.add_tasks([
                {"project_name": proj, "stage": GPT_STAGE_ASSETS, "name": "A1_角色", "prompt": "p1"},
                {"project_name": proj, "stage": GPT_STAGE_ASSETS, "name": "A2_场景", "prompt": "p2"},
            ])
            tab._current_project_name = proj
            tab._checked_projects = {proj}
            tab._submit_ai_stage(STAGE_GENERATE_KEYFRAMES, allow_checked_batch=True)
            deadline = time.monotonic() + 5.0
            while time.monotonic() < deadline and not submitted_jobs:
                time.sleep(0.03)
            assert len(submitted_jobs) == 1, f"Expected 1 STAGE_GENERATE_KEYFRAMES job submitted, got {submitted_jobs}"
            assert submitted_jobs[0]["stage"] == STAGE_GENERATE_KEYFRAMES
            assert submitted_jobs[0]["project_name"] == proj
            assert submitted_jobs[0]["context"]["existing_assets_count"] == 2
        finally:
            mgr.stop_all()
            tab.cleanup()
            tab.close()

    print("PASS - Test 12: v1.9.9 AI写关键帧 with non-empty asset tasks (no NameError)")


def test_13_rework_queue_prefilter_story_and_gpt(app):
    """Pre-filter AI rework queue submissions: Story Video requires red rework segments; GPT Asset/Keyframe rework requires user review notes."""
    from unittest.mock import patch
    from PyQt6.QtWidgets import QMessageBox
    from models.config_manager import ConfigManager
    from models.gpt_image_model import GPT_STAGE_ASSETS, GPT_STAGE_KEYFRAMES
    from models.story_edit_notes import load_project_edit_notes, save_project_edit_notes, set_segment_note
    from services.agy_runner import AgyRunnerManager
    from services.agy_stage_prompts import (
        STAGE_EDIT_AND_MERGE_VIDEO,
        STAGE_REWORK_ASSETS,
        STAGE_REWORK_KEYFRAMES,
        STAGE_REWORK_STORY_VIDEOS,
    )
    from views.gpt_image_tab import GptImageTabWidget
    from views.story_video_tab import StoryVideoTabWidget

    with tempfile.TemporaryDirectory() as tmp:
        tmp_path = Path(tmp)
        ws = tmp_path / "ws"
        story_root = tmp_path / "story_root"
        gpt_root = tmp_path / "gpt_root"
        ws.mkdir(parents=True)
        story_root.mkdir(parents=True)
        gpt_root.mkdir(parents=True)

        cm = ConfigManager(ws)
        cm.story_root_dir = str(story_root)
        cm.save()

        # ── Part A: Story Video AI Rework strict red-rework pre-filter ──
        for pname, mode in (
            ("01_有红色返修", "rework"),
            ("02_仅剪辑备注", "edit"),
            ("03_仅全局备注", "global"),
            ("04_完全无备注", "clean"),
        ):
            pd = story_root / pname
            sd = pd / "EP01_SC01_SEG01_10s_片段1"
            sd.mkdir(parents=True)
            (sd / "k1.png").write_bytes(b"\x89PNG\r\n\x1a\n" + b"\x00" * 32)
            (sd / "prompt.txt").write_text("测试提示词", encoding="utf-8")
            notes = load_project_edit_notes(pd, pname)
            if mode == "rework":
                set_segment_note(notes, sd.name, note_mode="rework", rework_note="人物穿帮请重做")
            elif mode == "edit":
                set_segment_note(notes, sd.name, note_mode="edit", edit_note="结尾裁掉 0.5 秒")
            elif mode == "global":
                notes["global_note"] = "全片加速 1.05x"
            save_project_edit_notes(pd, notes)

        submitted_story = []

        from PyQt6.QtCore import QObject as _QO, pyqtSignal as _sig

        class _FakeAgy(_QO):
            job_updated = _sig(dict)
            job_finished = _sig(dict)
            queue_changed = _sig(int, int)

            def __init__(self, sink):
                super().__init__()
                self.sink = sink

            def max_concurrency(self):
                return 3

            def get_counts(self):
                return (0, 0)

            def get_project_queue_state(self, *_a, **_k):
                return None

            def get_active_job_for_project(self, *_a, **_k):
                return None

            def get_config(self):
                return {"default_model": "", "max_concurrency": 3}

            def submit_stage(self, stage, project_name, project_dir="", context=None):
                rec = {
                    "stage": stage,
                    "project_name": project_name,
                    "project_dir": project_dir,
                    "stage_label": stage,
                    "stage_short": stage,
                    "job_id": f"j_{len(self.sink)+1}",
                }
                self.sink.append(rec)
                return rec

        story_agy = _FakeAgy(submitted_story)
        story_tab = StoryVideoTabWidget(plugin_server=None, config_manager=cm, agy_runner=story_agy)
        try:
            story_tab.reload_story_projects(from_watcher=False)
            story_tab._set_all_checked(True)
            app.processEvents()
            assert len(story_tab._checked_projects()) == 4

            info_popups = []
            with patch.object(QMessageBox, "information", side_effect=lambda *a, **k: info_popups.append(a[1:3])):
                # 1) All 4 checked -> ONLY 01_有红色返修 enters AI video rework queue!
                story_tab.on_trigger_story_ai_stage(STAGE_REWORK_STORY_VIDEOS)
                assert [j["project_name"] for j in submitted_story] == ["01_有红色返修"], submitted_story
                assert len(info_popups) == 0

                # 2) Only edit-note & clean projects selected -> 0 submitted + clear info popup!
                submitted_story.clear()
                non_rw_projs = [p for p in story_tab.projects if p["name"] != "01_有红色返修"]
                story_tab.on_trigger_story_ai_stage(STAGE_REWORK_STORY_VIDEOS, explicit_projects=non_rw_projs)
                assert submitted_story == [], submitted_story
                assert len(info_popups) == 1 and "无需 AI 视频返修" in info_popups[0][0]

                # 3) AI Edit & Merge stage is NOT blocked for edit-only / clean projects!
                story_tab.on_trigger_story_ai_stage(STAGE_EDIT_AND_MERGE_VIDEO, explicit_projects=non_rw_projs)
                assert len(submitted_story) == 3, submitted_story
        finally:
            story_tab.cleanup()
            story_tab.close()

        # ── Part B: GPT Image AI Asset / Keyframe Rework user-note pre-filter ──
        submitted_gpt = []
        gpt_agy = _FakeAgy(submitted_gpt)
        gpt_tab = GptImageTabWidget(plugin_server=None, config_manager=cm, agy_runner=gpt_agy)
        try:
            gpt_tab.model.set_projects_root_dir(gpt_root)
            all_gprojs = [
                "T01_仅资产有备注",
                "T02_仅关键帧有备注",
                "T03_仅关键帧有补插",
                "T04_有大任务总备注",
                "T05_完全无备注",
            ]
            for pn in all_gprojs:
                gpt_tab.model.add_tasks([
                    {"project_name": pn, "stage": GPT_STAGE_ASSETS, "name": "A1_角色", "prompt": "p_a"},
                    {"project_name": pn, "stage": GPT_STAGE_KEYFRAMES, "name": "01_镜1", "prompt": "p_k"},
                ])
            # Add specific user review notes
            t_a1 = next(t for t in gpt_tab.model.tasks if t["project_name"] == "T01_仅资产有备注" and t["stage"] == GPT_STAGE_ASSETS)
            gpt_tab.model.set_task_review(t_a1["id"], review_status="rework", review_note="服装改成红色")
            t_k2 = next(t for t in gpt_tab.model.tasks if t["project_name"] == "T02_仅关键帧有备注" and t["stage"] == GPT_STAGE_KEYFRAMES)
            gpt_tab.model.set_task_review(t_k2["id"], review_status="rework", review_note="景别拉近特写")
            gpt_tab.model.add_review_insert_slot("T03_仅关键帧有补插", GPT_STAGE_KEYFRAMES, after_name="01_镜1", note="在01后补插过渡特写")
            gpt_tab.model.set_project_review_note("T04_有大任务总备注", "全片光线太暗，统一提亮")

            gpt_tab._checked_projects = set(all_gprojs)
            gpt_popups = []
            with patch.object(QMessageBox, "information", side_effect=lambda *a, **k: gpt_popups.append(a[1:3])):
                # 1) AI返修资产 with all 5 checked -> ONLY T01_仅资产有备注 & T04_有大任务总备注 submitted!
                gpt_tab._submit_ai_stage(STAGE_REWORK_ASSETS, allow_checked_batch=True)
                assert {j["project_name"] for j in submitted_gpt} == {"T01_仅资产有备注", "T04_有大任务总备注"}, submitted_gpt

                # 2) AI返修关键帧 with all 5 checked -> ONLY T02, T03, T04 submitted!
                submitted_gpt.clear()
                gpt_tab._submit_ai_stage(STAGE_REWORK_KEYFRAMES, allow_checked_batch=True)
                assert {j["project_name"] for j in submitted_gpt} == {
                    "T02_仅关键帧有备注",
                    "T03_仅关键帧有补插",
                    "T04_有大任务总备注",
                }, submitted_gpt

                # 3) AI返修资产 when selected projects have NO asset notes -> 0 submitted + info popup!
                submitted_gpt.clear()
                gpt_tab._checked_projects = {"T02_仅关键帧有备注", "T05_完全无备注"}
                gpt_tab._submit_ai_stage(STAGE_REWORK_ASSETS, allow_checked_batch=True)
                assert submitted_gpt == [], submitted_gpt
                assert len(gpt_popups) == 1 and "无需 AI 返修" in gpt_popups[0][0]
        finally:
            gpt_tab.cleanup()
            gpt_tab.close()

    print("PASS - Test 13: AI rework queue auto pre-filter verified for Story Video, GPT Assets & GPT Keyframes")


def test_14_step8_anti_timeout_prompt_aliases_and_error_loop_breaker():
    """Verifies Step 8 anti-timeout media budget, edit_plan schema aliases, and _StreamErrorLoopDetector."""
    from services.agy_runner import _StreamErrorLoopDetector, is_stream_idle_timeout_error
    from services.story_edit_engine import parse_edit_plan

    # 1) Step 8 prompt enforces lightweight JPG budget, bans reading raw .mp4, and specifies exact engine keys
    p8 = build_stage_prompt(
        STAGE_EDIT_AND_MERGE_VIDEO,
        {
            "project_name": "T000054-测试",
            "story_project_dir": r"C:\tmp\T000054-测试",
        },
    )
    assert "严禁直接用 `read_file` 读取任何 `.mp4` 原始视频文件" in p8
    assert "400KB" in p8 and "单轮最多 `read_file` 2 张 JPG" in p8
    assert "`clips`" in p8 and "`color`" in p8 and "`bgm_tracks`" in p8 and "`subtitles`" in p8
    assert "status == 'completed'" in p8

    # 2) story_edit_engine accepts legacy/LLM aliases: segments -> clips, eq -> color, ass_subtitles -> subtitles
    with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmp:
        proj = Path(tmp) / "proj_alias"
        vids = proj / "videos"
        vids.mkdir(parents=True)
        clip1 = vids / "01_seg.mp4"
        assert _make_tiny_mp4(clip1)
        spec = parse_edit_plan(
            {
                "project_dir": str(proj),
                "segments": [{"source": str(clip1), "trim": [0.0, 1.0]}],
                "eq": {"enabled": True, "saturation": 1.18, "contrast": 1.06},
                "ass_subtitles": {"ass_content": "[Script Info]\nScriptType: v4.00+\n"},
            },
            probe_media=False,
        )
        assert len(spec["clips"]) == 1
        assert spec["color"]["enabled"] is True and spec["color"]["saturation"] == 1.18
        assert spec["subtitles"]["enabled"] is True and "v4.00+" in spec["subtitles"]["ass_content"]

    # 3) _StreamErrorLoopDetector replays the exact T000054 stream-idle-timeout loop and trips on 3rd error (2nd 5m gap)
    det = _StreamErrorLoopDetector()
    t = 1000.0
    assert det.observe(parse_stream_json_line('{"event":"init","conversation_id":"c1"}'), t) == ""
    t += 9.0
    assert det.observe(parse_stream_json_line('{"event":"step_update","step_update":{"step_index":1,"step_type":"agent_response","state":"DONE"}}'), t) == ""
    t += 1.0
    assert det.observe(parse_stream_json_line('{"event":"step_update","step_update":{"step_index":37,"tool_name":"read_file","state":"DONE"}}'), t) == ""
    t += 1.0
    assert det.observe(parse_stream_json_line('{"event":"step_update","step_update":{"step_index":38,"step_type":"system_message","state":"DONE"}}'), t) == ""

    # Error #39 after 300s stall (5m0s) -> count=1, long_gaps=1 -> keep waiting
    t += 300.0
    ev39 = parse_stream_json_line('{"event":"step_update","step_update":{"step_index":39,"step_type":"error_message","state":"ACTIVE"}}')
    assert det.observe(ev39, t) == ""
    # Duplicate DONE for same step_index=39 must NOT double count
    ev39_done = parse_stream_json_line('{"event":"step_update","step_update":{"step_index":39,"step_type":"error_message","state":"DONE","error":"stream idle timeout (5m0s)"}}')
    assert "stream idle timeout" in ev39_done["summary"]
    assert det.observe(ev39_done, t + 0.1) == ""
    assert det.streak_count == 1 and det.long_gap_count == 1

    # Error #40 after 38s -> count=2, long_gaps=1 -> still wait
    t += 38.0
    assert det.observe(parse_stream_json_line('{"event":"step_update","step_update":{"step_index":40,"step_type":"error_message","state":"DONE"}}'), t) == ""
    assert det.streak_count == 2 and det.long_gap_count == 1

    # Error #41 after 307s -> count=3, long_gaps=2 -> MUST TRIP EARLY!
    t += 307.0
    trip = det.observe(parse_stream_json_line('{"event":"step_update","step_update":{"step_index":41,"step_type":"error_message","state":"DONE"}}'), t)
    assert trip and "已提前熔断" in trip, f"Expected early circuit break, got: {trip!r}"
    assert is_stream_idle_timeout_error(trip)

    # 4) Transient 2 errors followed by healthy tool call MUST reset streak without tripping
    det2 = _StreamErrorLoopDetector()
    t2 = 2000.0
    det2.observe({"kind": "init"}, t2)
    t2 += 260.0
    assert det2.observe({"kind": "step_update", "step_index": 10, "step_type": "error_message", "state": "DONE"}, t2) == ""
    t2 += 20.0
    assert det2.observe({"kind": "step_update", "step_index": 11, "step_type": "error_message", "state": "DONE"}, t2) == ""
    t2 += 5.0
    assert det2.observe({"kind": "step_update", "step_index": 12, "tool_name": "run_command", "state": "DONE"}, t2) == ""
    assert det2.streak_count == 0 and det2.long_gap_count == 0

    # 5) 6 rapid consecutive errors with zero progress trips hard cap
    det3 = _StreamErrorLoopDetector()
    t3 = 3000.0
    det3.observe({"kind": "init"}, t3)
    for idx in range(1, 6):
        t3 += 10.0
        assert det3.observe({"kind": "step_update", "step_index": idx, "step_type": "error_message", "state": "DONE"}, t3) == ""
    t3 += 10.0
    trip_hard = det3.observe({"kind": "step_update", "step_index": 6, "step_type": "error_message", "state": "DONE"}, t3)
    assert trip_hard and "已提前熔断" in trip_hard

    print("PASS - Test 14: Step 8 anti-timeout prompt, edit_plan aliases & _StreamErrorLoopDetector verified")


def main():
    app = QApplication.instance() or QApplication(sys.argv)
    test_1_four_col_intake_and_atomic_rename()
    test_2_cross_process_file_lock_stress()
    test_3_ref_video_downloader_routing_and_ffmpeg()
    test_4_config_clamping_and_parsers()
    test_5_runner_concurrency_mutex_cancel_retry()
    test_6_all_seven_stage_prompts()
    test_7_gui_dialogs_and_live_agy_probe(app)
    test_8_multi_select_queue_and_badges(app)
    test_9_task_code_dedup_and_4col_anti_duplicate(app)
    test_10_windows_lockfree_rename_and_step2_inplace_resume(app)
    test_11_v198_zero_code_agy_installer_ai_prompt_and_login_ui(app)
    test_12_v199_submit_ai_keyframes_with_nonempty_asset_tasks(app)
    test_13_rework_queue_prefilter_story_and_gpt(app)
    test_14_step8_anti_timeout_prompt_aliases_and_error_loop_breaker()
    print("\nALL FLOWCUE v1.9.9 ANTIGRAVITY PIPELINE TESTS PASSED.")


if __name__ == "__main__":
    main()
