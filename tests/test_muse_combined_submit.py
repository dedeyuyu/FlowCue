# -*- coding: utf-8 -*-
"""Regression & end-to-end tests for combined multi-project Muse Sheet submission."""
import csv
import io
import json
import os
import subprocess
import sys
import tempfile
from pathlib import Path
from unittest.mock import MagicMock, patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from PyQt6.QtCore import Qt
from PyQt6.QtWidgets import QApplication, QMessageBox

from models.config_manager import ConfigManager
from models.story_edit_notes import load_project_edit_notes, save_project_edit_notes
from models.story_project_model import (
    STORY_PLATFORM_FLOW,
    STORY_PLATFORM_MUSE,
    set_story_segment_engine,
)
from services.agy_stage_prompts import STAGE_MUSE_SHEET_SUBMIT, build_stage_prompt
from services.muse_sheet_service import (
    IMAGE_URL_CACHE_FILENAME,
    MUSE_SHEET_HEADERS,
    MUSE_SHEET_TEMPLATE_ID,
    MUSE_SHEET_TEMPLATE_URL,
    SUBMIT_BATCH_MANIFEST_FILENAME,
    SUBMIT_BATCH_RESULT_FILENAME,
    SUBMIT_BATCH_SCRIPT_FILENAME,
    SUBMIT_BATCH_SUBDIR,
    SUBMIT_MANIFEST_FILENAME,
    build_combined_submission_batch,
    build_prefilled_sheet_row,
    parse_muse_sheet_csv,
)


def _make_csv(rows: list[list[str]], *, header: list[str] | None = None) -> str:
    buf = io.StringIO()
    w = csv.writer(buf)
    w.writerow(list(MUSE_SHEET_HEADERS) if header is None else header)
    for r in rows:
        w.writerow(r)
    return buf.getvalue()


def _row(
    task_id="",
    proj="P1",
    seg_type="剧情对白段",
    dur="10",
    ref_images="",
    prompt="demo",
    assigned_to="",
    assignee="",
    updated="",
    status="待领取",
    video="",
    qc_status="",
    fail="",
    rework_video="",
    upload_dir_id="",
    transcript="",
    std_dialogue="",
    sim="",
    sub_conclusion="",
    edit_memo="",
    rework_history="",
) -> list[str]:
    return [
        task_id, proj, seg_type, dur, ref_images, prompt, assigned_to, assignee, updated,
        status, video, qc_status, fail, rework_video, upload_dir_id, transcript,
        std_dialogue, sim, sub_conclusion, edit_memo, rework_history,
    ]


import struct
import zlib


def _make_valid_1x1_png(r: int = 10, g: int = 20, b: int = 30) -> bytes:
    def _chunk(ctype: bytes, data: bytes) -> bytes:
        crc = zlib.crc32(ctype + data) & 0xFFFFFFFF
        return struct.pack(">I", len(data)) + ctype + data + struct.pack(">I", crc)

    ihdr = struct.pack(">IIBBBBB", 1, 1, 8, 2, 0, 0, 0)
    raw = b"\x00" + bytes([r & 0xFF, g & 0xFF, b & 0xFF])
    return b"\x89PNG\r\n\x1a\n" + _chunk(b"IHDR", ihdr) + _chunk(b"IDAT", zlib.compress(raw)) + _chunk(b"IEND", b"")


def _write_png(path: Path, payload: bytes) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    # Use a valid PNG with payload stored in a valid tEXt chunk so Qt/libpng parses with zero warnings
    # while distinct payloads still yield distinct SHA-256 content hashes.
    base = _make_valid_1x1_png()
    txt_data = b"tag\x00" + payload
    crc = zlib.crc32(b"tEXt" + txt_data) & 0xFFFFFFFF
    txt_chunk = struct.pack(">I", len(txt_data)) + b"tEXt" + txt_data + struct.pack(">I", crc)
    # Insert tEXt right before the 12-byte IEND chunk
    path.write_bytes(base[:-12] + txt_chunk + base[-12:])
    return path


def _create_story_project(
    root: Path,
    name: str,
    task_id: str,
    segments_spec: list[dict],
) -> dict:
    pdir = root / name
    pdir.mkdir(parents=True, exist_ok=True)
    (pdir / ".story_meta.json").write_text(
        json.dumps({"task_id": task_id, "default_platform": STORY_PLATFORM_MUSE}, ensure_ascii=False),
        encoding="utf-8",
    )
    segs = []
    for idx, spec in enumerate(segments_spec, 1):
        sname = spec["name"]
        dir_name = sname if sname[:2].isdigit() else f"{idx:02d}_{sname}"
        sdir = pdir / dir_name
        sdir.mkdir(parents=True, exist_ok=True)
        (sdir / "prompt.txt").write_text(spec["prompt"], encoding="utf-8")
        imgs = []
        for fn, data in spec.get("images", []):
            p = _write_png(sdir / fn, data)
            imgs.append(str(p))
        plat = spec.get("platform", STORY_PLATFORM_MUSE)
        set_story_segment_engine(pdir, dir_name, plat)
        vpath = ""
        if spec.get("completed"):
            vp = pdir / "videos" / f"{dir_name}.mp4"
            vp.parent.mkdir(parents=True, exist_ok=True)
            vp.write_bytes(b"\x00\x00\x00\x18ftypmp42" + b"V" * 65536)
            vpath = str(vp)
        segs.append({
            "index": idx,
            "name": sname,
            "clean_stem": dir_name,
            "dir": str(sdir),
            "platform": plat,
            "duration": int(spec.get("duration", 10)),
            "completed": bool(spec.get("completed", False)),
            "video_path": vpath,
            "target_video_path": str(pdir / "videos" / f"{dir_name}.mp4"),
            "images": imgs,
            "prompt": spec["prompt"],
        })
    return {
        "name": name,
        "dir": str(pdir),
        "meta": {"task_id": task_id},
        "segments": segs,
    }


def _assert_ps1_ast_ok(ps_file: Path) -> None:
    cmd = (
        "$e=$null;$t=$null;"
        f"[void][System.Management.Automation.Language.Parser]::ParseFile('{str(ps_file).replace(chr(39), chr(39)*2)}',[ref]$t,[ref]$e);"
        "if($e -and $e.Count -gt 0){$e|ForEach-Object{Write-Error \"$($_.Extent.StartLineNumber): $($_.Message)\"};exit 1};"
        "Write-Host 'PS_AST_OK'"
    )
    chk = subprocess.run(
        ["powershell", "-NoProfile", "-Command", cmd],
        capture_output=True,
        text=True,
        timeout=20,
    )
    assert chk.returncode == 0 and "PS_AST_OK" in chk.stdout, (chk.returncode, chk.stdout, chk.stderr)


def test_1_precomputed_21_columns_dedup_and_void_rows():
    """Verifies software precomputes all 21-column fields, image SHA-256 dedup, segment_type, and void_rows."""
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp) / "stories"
        shared_hero = b"SAME_HERO_FACE_BYTES_" * 8
        unique_scene = b"UNIQUE_SCENE_BYTES_" * 8
        oral_img = b"ORAL_CTA_BYTES_" * 8
        cached_img = b"PREVIOUSLY_CACHED_BYTES_" * 8

        p1 = _create_story_project(root, "T101-故事甲", "T101", [
            {
                "name": "EP01_SEG01",
                "prompt": 'A boy smiles and says "Hola amigos, hoy empieza la historia."',
                "images": [("hero.png", shared_hero), ("scene1.png", unique_scene)],
            },
            {
                "name": "EP01_SEG02",
                "prompt": "Silent cinematic wide shot of mountain sunrise.",
                "images": [("hero_copy.png", shared_hero), ("cached.png", cached_img)],
            },
            {
                "name": "EP01_K1_ORAL",
                "prompt": 'Host says "Suscríbete ahora mismo."',
                "images": [("oral.png", oral_img)],
            },
            {
                "name": "EP01_SEG04_ACTIVE",
                "prompt": "Already active in live sheet.",
                "images": [("s4.png", b"S4" * 20)],
            },
            {
                "name": "EP01_SEG05_DONE",
                "prompt": "Already completed locally.",
                "images": [("s5.png", b"S5" * 20)],
                "completed": True,
            },
            {
                "name": "EP01_SEG06_FLOW",
                "prompt": "Flow engine segment ignored.",
                "images": [("s6.png", b"S6" * 20)],
                "platform": STORY_PLATFORM_FLOW,
            },
        ])
        p2 = _create_story_project(root, "T102-故事乙", "T102", [
            {
                "name": "EP01_SEG01",
                "prompt": 'Reworked scene "Gracias por esperar."',
                "images": [("rw1.png", b"RW1" * 20)],
            },
        ])

        # Pre-seed local image URL cache for cached_img in p1
        from services.muse_sheet_service import _file_sha256_short
        cached_sha = _file_sha256_short(Path(p1["segments"][1]["images"][1]))
        (Path(p1["dir"]) / IMAGE_URL_CACHE_FILENAME).write_text(
            json.dumps({
                cached_sha: {
                    "url": "https://drive.google.com/file/d/1CACHEDFILE0001/view?usp=drive_link",
                    "file_id": "1CACHEDFILE0001",
                    "filename": "cached.png",
                }
            }, ensure_ascii=False),
            encoding="utf-8",
        )

        # Live sheet rows:
        # Row 2: p1 EP01_SEG04_ACTIVE is already 进行中 (MUST be skipped!)
        # Row 3: p2 EP01_SEG01 R1 is 失败 (re-submitted as R2 with void_rows=[row 3]!)
        live_rows = parse_muse_sheet_csv(_make_csv([
            _row(task_id="T101::EP01_SEG04_ACTIVE::R1", proj="T101-故事甲", status="进行中", assignee="Muse-01"),
            _row(task_id="T102::EP01_SEG01::R1", proj="T102-故事乙", status="失败", fail="safety"),
        ]))["rows"]

        batch = build_combined_submission_batch(
            [p1, p2],
            live_rows,
            sheet_id=MUSE_SHEET_TEMPLATE_ID,
            sheet_tab="故事分镜任务",
            drive_root_id="ROOTDRIVEID1234567890",
            per_project_options={
                p2["dir"]: {
                    "global_notes": "无字幕",
                    "review_notes_map": {"EP01_SEG01": "光线调柔和"},
                }
            },
            assign_mode="auto_assign",
            batch_root_dir=root,
            write_files=True,
            write_per_project_manifests=True,
        )

        assert batch["total_projects"] == 2
        assert batch["total_items"] == 4  # p1: SEG01, SEG02, K1_ORAL; p2: SEG01 (R2)
        assert len(batch["skipped_active"]) == 1 and "EP01_SEG04_ACTIVE" in batch["skipped_active"][0]
        assert len(batch["skipped_completed"]) == 1 and "EP01_SEG05_DONE" in batch["skipped_completed"][0]

        # Image dedup accounting:
        # p1 total 5 imgs: hero(upload), scene1(upload), hero_copy(same sha -> reused!), cached(cache -> reused!), oral(upload) => 3 upload, 2 reused
        # p2 total 1 img: rw1(upload) => 1 upload, 0 reused
        assert batch["total_images"] == 6
        assert batch["unique_upload_images"] == 4
        assert batch["reused_images"] == 2

        items_by_tid = {it["task_id"]: it for it in batch["items"]}
        it_s1 = items_by_tid["T101::EP01_SEG01::R1"]
        it_s2 = items_by_tid["T101::EP01_SEG02::R1"]
        it_k1 = items_by_tid["T101::EP01_K1_ORAL::R1"]
        it_rw = items_by_tid["T102::EP01_SEG01::R2"]

        assert it_s1["segment_type"] == "剧情对白段（2关键帧）"
        assert "Hola amigos" in it_s1["standard_dialogue"]
        assert it_s2["segment_type"] == "剧情画面段（2关键帧）"
        assert it_s2["standard_dialogue"] == "无对白"
        assert it_s2["image_files"][1]["reused_url"] == "https://drive.google.com/file/d/1CACHEDFILE0001/view?usp=drive_link"
        assert it_k1["segment_type"] == "结尾口播段"

        # 21-column prefilled_row checks
        for it in batch["items"]:
            row21 = it["prefilled_row"]
            assert len(row21) == 21
            assert row21 == it["row_values"]
            assert row21[0] == it["task_id"]
            assert row21[1] == it["project_name"]
            assert row21[2] == it["segment_type"]
            assert row21[3] == "10"
            assert row21[5] == it["prompt"]
            assert row21[6] == ""  # left blank for AI to assign or open_pool
            assert row21[9] == "待领取"
            assert row21[16] == it["standard_dialogue"]
            assert row21[19] == it["edit_memo"]

        # Rework R2 void_rows & fail_note checks
        assert it_rw["round"] == 2
        assert it_rw["supersede_task_id"] == "T102::EP01_SEG01::R1"
        assert it_rw["supersede_row_number"] == 3
        assert len(it_rw["void_rows"]) == 1
        assert it_rw["void_rows"][0]["row_number"] == 3
        assert it_rw["void_rows"][0]["task_id"] == "T102::EP01_SEG01::R1"
        assert it_rw["void_rows"][0]["replaced_by"] == "T102::EP01_SEG01::R2"
        assert "光线调柔和" in it_rw["prefilled_row"][12]
        assert len(batch["void_rows"]) == 1

        # Verify files written on disk + per-project manifests kept updated
        mpath = Path(batch["manifest_path"])
        spath = Path(batch["script_path"])
        assert mpath.is_file() and mpath.name == SUBMIT_BATCH_MANIFEST_FILENAME
        assert spath.is_file() and spath.name == SUBMIT_BATCH_SCRIPT_FILENAME
        assert mpath.parent.name == SUBMIT_BATCH_SUBDIR
        assert (Path(p1["dir"]) / SUBMIT_MANIFEST_FILENAME).is_file()
        assert (Path(p2["dir"]) / SUBMIT_MANIFEST_FILENAME).is_file()

        # Verify PowerShell 5.1 AST syntax check on written .ps1
        _assert_ps1_ast_ok(spath)

        # Verify build_prefilled_sheet_row direct helper
        custom_r = build_prefilled_sheet_row(it_s1, ref_images_text="@image1(a.png): https://x", upload_dir_id="DIR123")
        assert len(custom_r) == 21 and custom_r[4].startswith("@image1") and custom_r[14] == "DIR123"

    print("PASS - Test 1: Precomputed 21-col rows, SHA-256 dedup, void_rows, files & PS1 AST check")


def test_2_ui_multi_project_enqueues_single_combined_job(app: QApplication):
    """Verifies checking multiple projects produces EXACTLY ONE agy_runner.submit_stage call."""
    from views.story_video_tab import StoryVideoTabWidget

    with tempfile.TemporaryDirectory() as tmp:
        sroot = Path(tmp) / "stories"
        p1 = _create_story_project(sroot, "T201-故事一", "T201", [
            {"name": "01_SEG01", "prompt": 'Line "Uno"', "images": [("a.png", b"A" * 40)]},
            {"name": "02_SEG02", "prompt": "Scene two", "images": [("b.png", b"B" * 40)]},
        ])
        p2 = _create_story_project(sroot, "T202-故事二", "T202", [
            {"name": "01_SEG01", "prompt": 'Line "Dos"', "images": [("c.png", b"C" * 40)]},
        ])
        p3 = _create_story_project(sroot, "T203-全完成", "T203", [
            {"name": "01_SEG01", "prompt": "Done seg", "images": [("d.png", b"D" * 40)], "completed": True},
        ])

        cm = ConfigManager(workspace_dir=tmp)
        cm.story_root_dir = str(sroot)
        cm.muse_sheet_url = MUSE_SHEET_TEMPLATE_URL
        cm.muse_sheet_tab = "故事分镜任务"
        cm.muse_drive_root_url = "https://drive.google.com/drive/folders/1DriveRootFolder1234567890"

        ps = MagicMock()
        ps.get_connected_clients.return_value = []
        mw = MagicMock()
        mw.browser_manager_model = MagicMock()
        mw.browser_manager_tab = MagicMock()

        tab = StoryVideoTabWidget(ps, cm, mw)
        try:
            tab.reload_story_projects()
            app.processEvents()

            # Check ALL 3 projects in the left project list
            assert tab.list_projects.count() == 3
            for i in range(tab.list_projects.count()):
                tab.list_projects.item(i).setCheckState(Qt.CheckState.Checked)

            fake_runner = MagicMock()
            fake_runner.submit_stage.return_value = {"job_id": "agy_batch_1", "already_queued": False}
            tab.agy_runner = fake_runner

            confirm_texts: list[str] = []

            def _accept_question(_parent, _title, text, *_args, **_kwargs):
                confirm_texts.append(text)
                return QMessageBox.StandardButton.Yes

            with patch("services.muse_sheet_service.fetch_muse_sheet_rows", return_value={"ok": True, "rows": [], "tab_name": "故事分镜任务", "fetched_at": "12:00:00"}), \
                 patch.object(QMessageBox, "question", side_effect=_accept_question):
                tab.on_muse_submit_to_sheet(include_rework=False, rework_only=False, assign_mode="auto_assign")

            # CRITICAL: MUST enqueue EXACTLY ONE job for all checked projects!
            assert fake_runner.submit_stage.call_count == 1, f"Expected 1 combined job, got {fake_runner.submit_stage.call_count}"
            call_args, call_kwargs = fake_runner.submit_stage.call_args
            assert call_args[0] == STAGE_MUSE_SHEET_SUBMIT
            ctx = call_kwargs["context"]
            assert ctx["project_count"] == 2  # T203 had only completed segments so skipped
            assert ctx["item_count"] == 3
            assert ctx["assign_mode"] == "auto_assign"
            assert ctx["batch_dedup_key"].startswith(f"muse_sheet_{MUSE_SHEET_TEMPLATE_ID}_")
            assert Path(ctx["manifest_path"]).is_file()
            assert Path(ctx["script_path"]).is_file()
            _assert_ps1_ast_ok(Path(ctx["script_path"]))

            # Confirmation summary checks
            assert len(confirm_texts) == 1
            assert "涉及项目：2 个（从已勾选 3 个中筛出）" in confirm_texts[0]
            assert "3 条" in confirm_texts[0] and "已完成 1 条" in confirm_texts[0]
            assert "合并为 1 条协同派单任务" in confirm_texts[0]

            # Verify open_pool menu mode + rework_only mode + right-click single segment
            fake_runner.submit_stage.reset_mock()
            with patch("services.muse_sheet_service.fetch_muse_sheet_rows", return_value={"ok": True, "rows": [], "tab_name": "故事分镜任务", "fetched_at": "12:00:01"}), \
                 patch.object(QMessageBox, "question", side_effect=_accept_question):
                tab.on_muse_submit_to_sheet(include_rework=False, rework_only=False, assign_mode="open_pool")
            assert fake_runner.submit_stage.call_count == 1
            assert fake_runner.submit_stage.call_args[1]["context"]["assign_mode"] == "open_pool"

            # Mark p3's completed segment as rework -> test rework_only mode
            notes_p3 = load_project_edit_notes(p3["dir"], p3["name"])
            notes_p3.setdefault("segments", {})["01_SEG01"] = {"note_mode": "rework", "rework_note": "画面抖动"}
            save_project_edit_notes(p3["dir"], notes_p3)
            fake_runner.submit_stage.reset_mock()
            with patch("services.muse_sheet_service.fetch_muse_sheet_rows", return_value={"ok": True, "rows": [], "tab_name": "故事分镜任务", "fetched_at": "12:00:02"}), \
                 patch.object(QMessageBox, "question", side_effect=_accept_question):
                tab.on_muse_submit_to_sheet(include_rework=False, rework_only=True, assign_mode="auto_assign")
            assert fake_runner.submit_stage.call_count == 1
            rw_ctx = fake_runner.submit_stage.call_args[1]["context"]
            assert rw_ctx["project_count"] == 1 and rw_ctx["item_count"] == 1

            # Right-click single-segment submit still works as 1 job with script_path
            fake_runner.submit_stage.reset_mock()
            with patch("services.muse_sheet_service.fetch_muse_sheet_rows", return_value={"ok": True, "rows": [], "tab_name": "故事分镜任务", "fetched_at": "12:00:03"}), \
                 patch.object(QMessageBox, "question", side_effect=_accept_question):
                tab.on_muse_submit_to_sheet(include_rework=True, only_project=p1, only_segment_names=["01_SEG01"])
            assert fake_runner.submit_stage.call_count == 1
            single_ctx = fake_runner.submit_stage.call_args[1]["context"]
            assert single_ctx["project_count"] == 1 and single_ctx["item_count"] == 1
            assert Path(single_ctx["script_path"]).is_file()
        finally:
            tab.cleanup()
            tab.close()

    print("PASS - Test 2: StoryVideoTab multi-project combined enqueue (all 4 menu modes + right-click single segment)")


def test_3_ps1_script_end_to_end_execution_with_mock_clis():
    """Runs the real generated PowerShell 5.1 script against mock gdrive/gsheets shims end-to-end."""
    with tempfile.TemporaryDirectory() as tmp:
        tmp_p = Path(tmp)
        root = tmp_p / "stories"
        shared_bytes = b"SHARED_REF_PORTRAIT_999" * 6
        p1 = _create_story_project(root, "T301-测试项目A", "T301", [
            {"name": "SEG01", "prompt": 'Scene 1 "Hola"', "images": [("hero.png", shared_bytes), ("bg1.png", b"BG1" * 20)]},
            {"name": "SEG02", "prompt": "Scene 2 silent", "images": [("hero2.png", shared_bytes)]},
            {"name": "SEG03_LIVE_DUP", "prompt": "Concurrently added", "images": [("dup.png", b"DUP" * 20)]},
        ])
        p2 = _create_story_project(root, "T302-测试项目B", "T302", [
            {"name": "SEG01", "prompt": 'Rework "Nuevo"', "images": [("p2_1.png", b"P2A" * 20)]},
        ])

        # Local CSV fetch knew about Row 2 (T302::SEG01::R1 failed)
        csv_rows = parse_muse_sheet_csv(_make_csv([
            _row(task_id="T302::SEG01::R1", proj="T302-测试项目B", status="失败", fail="old fail"),
        ]))["rows"]

        batch = build_combined_submission_batch(
            [p1, p2],
            csv_rows,
            sheet_id=MUSE_SHEET_TEMPLATE_ID,
            sheet_tab="故事分镜任务",
            drive_root_id="DRIVE_ROOT_9999999999",
            assign_mode="auto_assign",
            batch_root_dir=root,
            write_files=True,
        )
        assert batch["total_items"] == 4

        # Build mock gdrive.cmd & gsheets.cmd backed by a tiny Python mock dispatcher
        mock_bin = tmp_p / "mock_bin"
        mock_bin.mkdir()
        state_file = tmp_p / "mock_state.json"
        # Live sheet has:
        # Row 1: 21 headers
        # Row 2: T302::SEG01::R1 (失败 -> should be voided!)
        # Row 3: T301::SEG03_LIVE_DUP::R1 (待领取 -> concurrently added! Script MUST live-dedup skip it!)
        # Row 4: T300::OLD::R1 (进行中, assignee=Muse-A -> should appear in active_workload!)
        # Row 5: T300::OLD2::R1 (已分配, assigned_to=Muse-B -> should appear in active_workload!)
        live_story_values = [
            list(MUSE_SHEET_HEADERS),
            _row(task_id="T302::SEG01::R1", proj="T302-测试项目B", status="失败", rework_history="R1初稿"),
            _row(task_id="T301::SEG03_LIVE_DUP::R1", proj="T301-测试项目A", status="待领取"),
            _row(task_id="T300::OLD::R1", proj="T300", status="进行中", assignee="Muse-A"),
            _row(task_id="T300::OLD2::R1", proj="T300", status="已分配", assigned_to="Muse-B"),
        ]
        mock_state = {
            "next_id": 100,
            "folders": {},
            "uploads": [],
            "batch_calls": [],
            "sheets": {
                "故事分镜任务": live_story_values,
                "总控看板": [
                    ["指标", "值"],
                    ["成品上传云端根目录", "https://drive.google.com/drive/folders/1OUTPUTROOT1234567890"],
                ],
                "人员表": [["Muse名称", "角色", "状况", "负责板块"], ["Muse-A", "成员", "在岗", "故事视频"]],
                "授权与测试": [["Muse名称", "授权测试结论"], ["Muse-A", "通过（可领单）"]],
                "重要通知": [["发布时间", "重要级别", "通知内容", "发布人"]],
            },
        }
        state_file.write_text(json.dumps(mock_state, ensure_ascii=False), encoding="utf-8")

        mock_py = mock_bin / "mock_cli.py"
        mock_py.write_text(
            """# -*- coding: utf-8 -*-
import json, sys
from pathlib import Path

tool = sys.argv[1]
args = sys.argv[2:]
state_path = Path(sys.argv[0]).parent.parent / "mock_state.json"
st = json.loads(state_path.read_text(encoding="utf-8"))

def save():
    state_path.write_text(json.dumps(st, ensure_ascii=False, indent=2), encoding="utf-8")

if "--version" in args:
    print(f"{tool} version mock-1.0")
    sys.exit(0)

if tool == "gdrive":
    ns, cmd = args[0], args[1]
    if ns == "readonly" and cmd == "ls":
        fid = args[2]
        children = st["folders"].get(fid, [])
        print(json.dumps({"files": children}, ensure_ascii=False))
        sys.exit(0)
    if ns == "mutate" and cmd == "mkdir":
        name = args[2]
        parent = args[args.index("--parent") + 1]
        st["next_id"] += 1
        nid = f"FLD_{st['next_id']}"
        st["folders"].setdefault(parent, []).append({"id": nid, "name": name, "mimeType": "application/vnd.google-apps.folder"})
        save()
        print(json.dumps({"id": nid, "name": name}, ensure_ascii=False))
        sys.exit(0)
    if ns == "mutate" and cmd == "upload":
        fp = args[2]
        parent = args[args.index("--parent") + 1]
        fn = Path(fp).name
        st["next_id"] += 1
        nid = f"FILE_{st['next_id']}"
        st["folders"].setdefault(parent, []).append({"id": nid, "name": fn, "mimeType": "image/png"})
        st["uploads"].append({"file": fn, "parent": parent, "id": nid})
        save()
        print(json.dumps({"id": nid, "name": fn}, ensure_ascii=False))
        sys.exit(0)

if tool == "gsheets":
    ns, cmd = args[0], args[1]
    if ns == "readonly" and cmd == "read":
        rng = args[3]
        tab = rng.split("!")[0].strip("'")
        vals = st["sheets"].get(tab, [])
        print(json.dumps({"range": rng, "values": vals}, ensure_ascii=False))
        sys.exit(0)
    if ns == "mutate" and cmd == "batch":
        ops_path = args[args.index("-f") + 1]
        ops = json.loads(Path(ops_path).read_text(encoding="utf-8"))
        st["batch_calls"].append({"sheet_id": args[2], "ops": ops})
        save()
        print(json.dumps({"ok": True, "ops_count": len(ops)}, ensure_ascii=False))
        sys.exit(0)

sys.stderr.write(f"Unhandled mock call: {tool} {args}\\n")
sys.exit(2)
""",
            encoding="utf-8",
        )
        for cli_name in ("gdrive", "gsheets"):
            (mock_bin / f"{cli_name}.cmd").write_text(
                f'@echo off\r\n"{sys.executable}" "{mock_py}" {cli_name} %*\r\n',
                encoding="utf-8",
            )

        env = os.environ.copy()
        env["PATH"] = str(mock_bin) + os.pathsep + env.get("PATH", "")
        proc = subprocess.run(
            ["powershell", "-NoProfile", "-ExecutionPolicy", "Bypass", "-File", batch["script_path"]],
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            env=env,
            timeout=30,
        )
        assert proc.returncode == 0, f"PS1 failed:\nSTDOUT:\n{proc.stdout}\nSTDERR:\n{proc.stderr}"
        assert "SCRIPT_OK=1" in proc.stdout

        res = json.loads(Path(batch["result_path"]).read_text(encoding="utf-8"))
        final_st = json.loads(state_file.read_text(encoding="utf-8"))

        assert res["ok"] is True
        assert res["skipped_live_count"] == 1
        assert res["skipped_live_ids"] == ["T301::SEG03_LIVE_DUP::R1"]
        assert res["written_count"] == 3  # p1 SEG01, p1 SEG02, p2 SEG01 R2
        assert res["voided_count"] == 1
        assert res["voided_rows"][0]["row_number"] == 2
        assert res["voided_rows"][0]["task_id"] == "T302::SEG01::R1"
        assert res["appended_start_row"] == 6
        assert res["appended_end_row"] == 8
        assert res["appended_range"] == "故事分镜任务!A6:U8"
        assert res["col_letters"]["assigned_to"] == "G"
        assert res["col_letters"]["status_raw"] == "J"

        # Verify active_workload precomputed from live sheet
        assert res["active_workload"]["Muse-A"] == 1
        assert res["active_workload"]["Muse-B"] == 1

        # Verify SHA-256 dedup actually avoided uploading hero2.png!
        # Uploaded files: p1 hero.png, p1 bg1.png, p2 p2_1.png => EXACTLY 3 uploads, 1 reused!
        assert res["uploaded_count"] == 3, final_st["uploads"]
        assert res["reused_image_count"] == 1
        assert len(final_st["uploads"]) == 3
        assert (Path(p1["dir"]) / IMAGE_URL_CACHE_FILENAME).is_file()

        # Verify EXACTLY ONE gsheets mutate batch call containing BOTH void ops + 1 contiguous 21-col write!
        assert len(final_st["batch_calls"]) == 1
        ops = final_st["batch_calls"][0]["ops"]
        assert len(ops) == 3  # void status J2, void history U2, new rows A6:U8
        assert ops[0]["range"] == "故事分镜任务!J2:J2" and ops[0]["data"] == [["已作废（返修替换）"]]
        assert ops[1]["range"] == "故事分镜任务!U2:U2" and "已被 T302::SEG01::R2 替换" in ops[1]["data"][0][0]
        assert "R1初稿" in ops[1]["data"][0][0]
        assert ops[2]["range"] == "故事分镜任务!A6:U8" and ops[2]["value_input"] == "RAW"
        rows_written = ops[2]["data"]
        assert len(rows_written) == 3
        for r in rows_written:
            assert len(r) == 21
            assert r[6] == ""        # Col G blank for AI auto_assign
            assert r[9] == "待领取"   # Col J default 待领取
            assert r[14].startswith("FLD_")  # Col O pure Drive Folder ID created under 1OUTPUTROOT...
            assert "@image1(" in r[4] and "https://drive.google.com/file/d/FILE_" in r[4]
        # Verify p1 SEG01 @image1 and p1 SEG02 @image1 reused the EXACT same Drive file ID!
        assert rows_written[0][4].splitlines()[0].split(": ")[1] == rows_written[1][4].splitlines()[0].split(": ")[1]

        # Verify lightweight aux files were dumped
        for k in ("dashboard", "members", "auth", "notices", "sheet_ops"):
            assert Path(res["aux_files"][k]).is_file()

    print("PASS - Test 3: Generated PowerShell 5.1 script executes end-to-end (dedup, void, 1 batch write, workload)")


def test_4_stage_prompt_combined_mode_and_token_efficiency():
    """Verifies STAGE_MUSE_SHEET_SUBMIT prompt references combined manifest, prebuilt script, and lightweight AI-only step."""
    ctx_auto = {
        "project_name": "批量Muse派单(3项目·9镜): T101等",
        "project_names": ["T101-故事甲", "T102-故事乙", "T103-故事丙"],
        "project_count": 3,
        "project_dir": "D:/stories",
        "manifest_path": "D:/stories/.muse_submit_batch/_muse_sheet_submit_batch.json",
        "script_path": "D:/stories/.muse_submit_batch/_muse_batch_upload_and_write.ps1",
        "result_path": "D:/stories/.muse_submit_batch/_muse_sheet_batch_result.json",
        "aux_dir": "D:/stories/.muse_submit_batch/aux",
        "sheet_id": MUSE_SHEET_TEMPLATE_ID,
        "sheet_tab": "故事分镜任务",
        "drive_root_id": "ROOT1234567890",
        "assign_mode": "auto_assign",
        "item_count": 9,
        "total_images": 20,
        "unique_upload_images": 14,
        "reused_images": 6,
        "void_count": 2,
    }
    p_auto = build_stage_prompt(STAGE_MUSE_SHEET_SUBMIT, ctx_auto)
    assert "_muse_sheet_submit_batch.json" in p_auto
    assert "_muse_batch_upload_and_write.ps1" in p_auto
    assert "_muse_sheet_batch_result.json" in p_auto
    assert "powershell -NoProfile -ExecutionPolicy Bypass -File" in p_auto
    assert "active_workload" in p_auto
    assert "严禁重读完整任务表" in p_auto
    assert "人员表" in p_auto and "重要通知" in p_auto and "副组长" in p_auto
    assert "auto_assign" in p_auto
    # Must NOT embed the old multi-hundred-line inline PS1 snippet in combined script mode!
    assert "function _EnsureFolder" not in p_auto

    ctx_pool = dict(ctx_auto, assign_mode="open_pool")
    p_pool = build_stage_prompt(STAGE_MUSE_SHEET_SUBMIT, ctx_pool)
    assert "open_pool" in p_pool
    assert "无需改任务表" in p_pool
    assert "重要通知" in p_pool

    # Ensure single quotes in script_path are safely PowerShell-escaped
    ctx_quote = dict(ctx_auto, script_path="D:/stories/A's/.muse_submit_batch/_muse_batch_upload_and_write.ps1")
    p_q = build_stage_prompt(STAGE_MUSE_SHEET_SUBMIT, ctx_quote)
    assert "A''s" in p_q

    print("PASS - Test 4: Combined STAGE_MUSE_SHEET_SUBMIT prompt (auto_assign, open_pool, PS escaping & slim length)")


def test_5_ps1_empty_sheet_and_custom_columns_fallback():
    """Verifies PS1 auto-writes 21 headers on an empty sheet AND preserves custom columns on reordered sheets."""
    def _run_case(sheet_values: list[list[str]], *, has_dashboard: bool) -> tuple[dict, list[dict]]:
        with tempfile.TemporaryDirectory() as tmp:
            tmp_p = Path(tmp)
            root = tmp_p / "stories"
            p1 = _create_story_project(root, "T501-测试", "T501", [
                {"name": "SEG01", "prompt": 'Test "Hola"', "images": [("k1.png", b"K1" * 20)]},
            ])
            batch = build_combined_submission_batch(
                [p1], [],
                sheet_id=MUSE_SHEET_TEMPLATE_ID,
                sheet_tab="故事视频",
                drive_root_id="DRV_ROOT_5555555555",
                assign_mode="open_pool",
                batch_root_dir=root,
                write_files=True,
            )
            mock_bin = tmp_p / "mock_bin"
            mock_bin.mkdir()
            state_file = tmp_p / "mock_state.json"
            sheets_map = {"故事视频": sheet_values}
            if has_dashboard:
                sheets_map["总控看板"] = []
            state_file.write_text(
                json.dumps({"next_id": 500, "folders": {}, "uploads": [], "batch_calls": [], "sheets": sheets_map}, ensure_ascii=False),
                encoding="utf-8",
            )
            mock_py = mock_bin / "mock_cli.py"
            mock_py.write_text(
                """# -*- coding: utf-8 -*-
import json, sys
from pathlib import Path
tool, args = sys.argv[1], sys.argv[2:]
sp = Path(sys.argv[0]).parent.parent / "mock_state.json"
st = json.loads(sp.read_text(encoding="utf-8"))
if "--version" in args:
    print(f"{tool} mock")
    sys.exit(0)
if tool == "gdrive":
    ns, cmd = args[0], args[1]
    if ns == "readonly" and cmd == "ls":
        print(json.dumps({"files": st["folders"].get(args[2], [])}, ensure_ascii=False))
        sys.exit(0)
    if ns == "mutate" and cmd in ("mkdir", "upload"):
        parent = args[args.index("--parent") + 1]
        st["next_id"] += 1
        nid = f"ID_{st['next_id']}"
        mime = "application/vnd.google-apps.folder" if cmd == "mkdir" else "image/png"
        nm = args[2] if cmd == "mkdir" else Path(args[2]).name
        st["folders"].setdefault(parent, []).append({"id": nid, "name": nm, "mimeType": mime})
        sp.write_text(json.dumps(st, ensure_ascii=False), encoding="utf-8")
        print(json.dumps({"id": nid, "name": nm}, ensure_ascii=False))
        sys.exit(0)
if tool == "gsheets":
    ns, cmd = args[0], args[1]
    if ns == "readonly" and cmd == "read":
        tab = args[3].split("!")[0].strip("'")
        print(json.dumps({"values": st["sheets"].get(tab, [])}, ensure_ascii=False))
        sys.exit(0)
    if ns == "mutate" and cmd == "batch":
        ops = json.loads(Path(args[args.index("-f") + 1]).read_text(encoding="utf-8"))
        st["batch_calls"].append(ops)
        sp.write_text(json.dumps(st, ensure_ascii=False), encoding="utf-8")
        print(json.dumps({"ok": True}))
        sys.exit(0)
sys.exit(2)
""",
                encoding="utf-8",
            )
            for cli_name in ("gdrive", "gsheets"):
                (mock_bin / f"{cli_name}.cmd").write_text(
                    f'@echo off\r\n"{sys.executable}" "{mock_py}" {cli_name} %*\r\n',
                    encoding="utf-8",
                )
            env = os.environ.copy()
            env["PATH"] = str(mock_bin) + os.pathsep + env.get("PATH", "")
            proc = subprocess.run(
                ["powershell", "-NoProfile", "-ExecutionPolicy", "Bypass", "-File", batch["script_path"]],
                capture_output=True, text=True, encoding="utf-8", errors="replace", env=env, timeout=30,
            )
            assert proc.returncode == 0, (proc.stdout, proc.stderr)
            res = json.loads(Path(batch["result_path"]).read_text(encoding="utf-8"))
            st = json.loads(state_file.read_text(encoding="utf-8"))
            return res, st["batch_calls"][0]

    # Case A: Brand-new empty sheet -> writes 21 headers to A1:U1 + row to A2:U2, fallback upload dir under 02_成品视频
    res_empty, ops_empty = _run_case([], has_dashboard=False)
    assert res_empty["ok"] is True and res_empty["is_standard_21"] is True
    assert res_empty["appended_range"] == "故事视频!A2:U2"
    assert len(ops_empty) == 2
    assert ops_empty[0]["range"] == "故事视频!A1:U1" and ops_empty[0]["data"] == [list(MUSE_SHEET_HEADERS)]
    assert ops_empty[1]["range"] == "故事视频!A2:U2" and len(ops_empty[1]["data"][0]) == 21
    assert ops_empty[1]["data"][0][14].startswith("ID_")  # fallback 02_成品视频 folder ID

    # Case B: Custom reordered sheet with extra user column B -> writes ONLY mapped columns, NEVER touches B!
    custom_hdr = ["子任务编号", "老板自定义列", "进度", "完整视频提示词", "参考图链接清单", "所属故事主任务"]
    res_cust, ops_cust = _run_case([custom_hdr], has_dashboard=False)
    assert res_cust["ok"] is True and res_cust["is_standard_21"] is False
    touched_ranges = [op["range"] for op in ops_cust]
    assert not any("!B" in rng for rng in touched_ranges), f"Must not touch custom col B: {touched_ranges}"
    assert "故事视频!A2:A2" in touched_ranges
    assert "故事视频!C2:C2" in touched_ranges
    assert "故事视频!D2:D2" in touched_ranges
    assert "故事视频!E2:E2" in touched_ranges
    assert "故事视频!F2:F2" in touched_ranges

    print("PASS - Test 5: PS1 empty-sheet header init, fallback 02_成品视频 dir & custom-column preservation")


def main():
    app = QApplication.instance() or QApplication(sys.argv)
    test_1_precomputed_21_columns_dedup_and_void_rows()
    test_2_ui_multi_project_enqueues_single_combined_job(app)
    test_3_ps1_script_end_to_end_execution_with_mock_clis()
    test_4_stage_prompt_combined_mode_and_token_efficiency()
    test_5_ps1_empty_sheet_and_custom_columns_fallback()
    print("\nALL COMBINED MUSE SUBMIT TESTS PASSED.")


if __name__ == "__main__":
    main()
