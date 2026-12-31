# -*- coding: utf-8 -*-
"""Regression tests for Muse Google Sheets + Drive collaboration (Option A)."""
import csv
import io
import json
import os
import sys
import tempfile
import time
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from PyQt6.QtWidgets import QApplication, QMessageBox

from models.config_manager import ConfigManager
from models.story_project_model import (
    MUSE_DEFAULT_DURATION,
    MUSE_MAX_DURATION,
    MUSE_MAX_REF_IMAGES,
    MUSE_MIN_DURATION,
    STORY_PLATFORM_FLOW,
    STORY_PLATFORM_MUSE,
    set_story_segment_engine,
    validate_segment_engine_constraints,
)
from services.agy_stage_prompts import STAGE_MUSE_SHEET_SUBMIT, STAGE_META, build_stage_prompt
from services.muse_sheet_service import (
    DEFAULT_MUSE_SHEET_TAB,
    DOWNLOAD_TRACKER_FILENAME,
    MIN_VALID_VIDEO_BYTES,
    MUSE_SHEET_HEADERS,
    MUSE_SHEET_TEMPLATE_ID,
    MUSE_SHEET_TEMPLATE_URL,
    SUBMIT_MANIFEST_FILENAME,
    build_batch_upload_ps1_snippet,
    build_csv_export_url,
    build_submission_manifest,
    compute_project_muse_status,
    download_muse_segment_video,
    extract_drive_folder_id,
    extract_first_http_url,
    extract_spreadsheet_id,
    fetch_muse_sheet_rows,
    load_download_tracker,
    make_task_id,
    normalize_sheet_row_status,
    parse_muse_sheet_csv,
    parse_round_number,
    summarize_muse_projects,
)


def _make_csv(rows: list[list[str]], *, header: list[str] | None = None, bom: bool = False) -> str:
    buf = io.StringIO()
    w = csv.writer(buf)
    w.writerow(list(MUSE_SHEET_HEADERS) if header is None else header)
    for r in rows:
        w.writerow(r)
    txt = buf.getvalue()
    return ("\ufeff" + txt) if bom else txt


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
    # Legacy alias keyword helpers kept so callers can pass seg/rnd/folder succinctly
    seg="",
    rnd="",
    folder="",
) -> list[str]:
    del seg, rnd
    refs = ref_images or folder
    return [
        task_id, proj, seg_type, dur, refs, prompt, assigned_to, assignee, updated,
        status, video, qc_status, fail, rework_video, upload_dir_id, transcript,
        std_dialogue, sim, sub_conclusion, edit_memo, rework_history,
    ]


def test_1_url_extractors_and_ids():
    sid = MUSE_SHEET_TEMPLATE_ID
    assert extract_spreadsheet_id(MUSE_SHEET_TEMPLATE_URL) == sid
    assert extract_spreadsheet_id(f"https://docs.google.com/spreadsheets/d/{sid}/edit?gid=123#gid=123") == sid
    assert extract_spreadsheet_id(sid) == sid
    assert extract_spreadsheet_id("") == ""
    assert extract_spreadsheet_id("not-a-valid-id") == ""

    fid = "1AbCdEfGhIjKlMnOpQrStUvWxYz012345"
    assert extract_drive_folder_id(f"https://drive.google.com/drive/folders/{fid}?usp=sharing") == fid
    assert extract_drive_folder_id(f"https://drive.google.com/drive/u/0/folders/{fid}") == fid
    assert extract_drive_folder_id(fid) == fid
    assert extract_drive_folder_id("") == ""

    csv_url = build_csv_export_url(sid, "故事视频")
    assert sid in csv_url and "gviz/tq" in csv_url and "tqx=out:csv" in csv_url and "headers=1" in csv_url and "sheet=" in csv_url

    assert extract_first_http_url("成品: https://drive.google.com/file/d/ABC1234567890/view?usp=sharing （已传）").startswith("https://drive.google.com/file/d/ABC1234567890")
    assert extract_first_http_url("无链接") == ""

    assert make_task_id("项目A", "SEG01", 1) == "项目A::SEG01::R1"
    assert make_task_id("项目A", "SEG01", 2, project_task_id="T0001") == "T0001::SEG01::R2"
    assert parse_round_number("T0001::SEG01::R3", "") == 3
    assert parse_round_number("T0001::SEG01", "R2") == 2
    assert parse_round_number("T0001::SEG01", "4") == 4
    assert parse_round_number("", "") == 1
    print("PASS - Test 1: URL extractors, task IDs & round parser")


def test_2_csv_parsing_and_status_normalization():
    # Normalization rules
    assert normalize_sheet_row_status("") == "pending"
    assert normalize_sheet_row_status("待分配") == "pending"
    assert normalize_sheet_row_status("已分配") == "pending"
    assert normalize_sheet_row_status("待领取") == "pending"
    assert normalize_sheet_row_status("进行中") == "running"
    assert normalize_sheet_row_status("生成中") == "running"
    assert normalize_sheet_row_status("已领取") == "running"
    assert normalize_sheet_row_status("已完成") == "done"
    assert normalize_sheet_row_status("已修改") == "done"
    assert normalize_sheet_row_status("待修改", "https://example.com/old.mp4") == "rework"
    assert normalize_sheet_row_status("已完成", "https://example.com/old.mp4", qc_status="不合格") == "rework"
    assert normalize_sheet_row_status("已修改", "https://example.com/old.mp4", rework_video_url="https://example.com/new.mp4", qc_status="不合格") == "done"
    assert normalize_sheet_row_status("进行中", "https://drive.google.com/file/d/AAA111222333/view") == "done"
    assert normalize_sheet_row_status("", "https://example.com/a.mp4") == "done"
    # Void & failed stay void/failed even if a stale video URL is present
    assert normalize_sheet_row_status("失败", "https://example.com/old.mp4") == "failed"
    assert normalize_sheet_row_status("已作废（返修替换）", "https://example.com/old.mp4") == "void"

    # Standard 21-column 故事分镜任务 header verification
    assert len(MUSE_SHEET_HEADERS) == 21
    assert MUSE_SHEET_HEADERS[0] == "子任务编号"
    assert MUSE_SHEET_HEADERS[9] == "进度"
    assert MUSE_SHEET_HEADERS[10].startswith("成品视频链接")
    assert MUSE_SHEET_HEADERS[13] == "修改/重做视频链接"
    assert MUSE_SHEET_HEADERS[20].startswith("返修历史归档")

    # Valid BOM CSV with multiline prompt
    csv_ok = _make_csv(
        [
            _row(
                task_id="T01::SEG01::R1",
                proj="故事A",
                prompt="第一行\n第二行“Hola”",
                status="待领取",
                folder="https://drive.google.com/drive/folders/1AbCdEfGhIjKlMnOpQrStUvWxYz",
            ),
            [""] * 21,  # blank row ignored
        ],
        bom=True,
    )
    res = parse_muse_sheet_csv(csv_ok)
    assert res["ok"] is True and len(res["rows"]) == 1
    assert "第二行" in res["rows"][0]["prompt"]
    assert res["rows"][0]["status"] == "pending"
    assert res["rows"][0]["round"] == 1
    assert res["header_row_index"] == 1

    # HTML login page rejection
    res_html = parse_muse_sheet_csv("<!DOCTYPE html><html><head><title>Sign in</title></head></html>")
    assert res_html["ok"] is False and "登录页" in res_html["error"]

    # Wrong tab silent fallback guard (unrelated header)
    res_bad = parse_muse_sheet_csv("日期,组长,文案,备注\n2026-12-17,张三,hi,ok\n", tab_name="故事视频")
    assert res_bad["ok"] is False and "标准表头" in res_bad["error"]

    # Empty CSV
    assert parse_muse_sheet_csv("")["ok"] is True
    assert parse_muse_sheet_csv("")["rows"] == []

    # Alias header support & legacy 17-column compatibility
    res_alias = parse_muse_sheet_csv(_make_csv([["T1::S1::R2", "P", "S1", "done"]], header=["task_id", "project", "segment", "status"]))
    assert res_alias["ok"] is True and res_alias["rows"][0]["round"] == 2 and res_alias["rows"][0]["status"] == "done"

    legacy_hdr = ["任务ID", "项目名", "分镜名", "轮次", "尺寸", "时长(秒)", "指定模型", "素材链接", "图序清单", "提示词", "注意事项", "提交时间", "状态", "领取人", "更新时间", "成品链接", "失败/备注"]
    res_leg = parse_muse_sheet_csv(_make_csv([["T1::S1::R1", "P", "S1", "R1", "9:16", "10", "", "", "", "hi", "", "", "已完成", "小李", "", "https://example.com/v.mp4", ""]], header=legacy_hdr))
    assert res_leg["ok"] is True and res_leg["rows"][0]["video_url"] == "https://example.com/v.mp4" and res_leg["rows"][0]["assignee"] == "小李"

    # Header-driven resilience: extra title & blank rows above header, shuffled/inserted/deleted columns, ZERO positional leakage!
    buf = io.StringIO()
    w = csv.writer(buf)
    w.writerow(["这是老板手动插入的标题说明行"])
    w.writerow([])
    w.writerow(["自定义废话列", "修改/重做视频链接", "进度", "随便插入的备注", "成品视频链接（单段独立视频链接）", "子任务编号", "所属故事主任务"])
    w.writerow(["noise", "", "待修改", "memo", "https://drive.google.com/file/d/1OLDVIDEO111222/view", "01-T000006-测试故事", "T000006-测试故事"])
    w.writerow([])
    w.writerow(["noise2", "https://drive.google.com/file/d/1NEWVIDEO333444/view", "已修改", "memo2", "https://drive.google.com/file/d/1OLDVIDEO111222/view", "02-T000006-测试故事", "T000006-测试故事"])
    res_flex = parse_muse_sheet_csv(buf.getvalue())
    assert res_flex["ok"] is True and res_flex["header_row_index"] == 3 and len(res_flex["rows"]) == 2
    r1, r2 = res_flex["rows"]
    # Deleted optional column (e.g. 提示词 / 领取人) MUST stay "" (no positional fallback!)
    assert r1["prompt"] == "" and r1["assignee"] == "" and r1["duration"] == ""
    assert r1["task_id"] == "01-T000006-测试故事" and r1["status"] == "rework"
    assert r2["task_id"] == "02-T000006-测试故事" and r2["status"] == "done"
    assert "1NEWVIDEO333444" in r2["video_url"] and "1OLDVIDEO111222" in r2["orig_video_url"]
    print("PASS - Test 2: CSV parsing (21-col/legacy/BOM/multiline/shuffled/deleted/inserted rows) & status normalization")


def test_3_fetch_http_error_handling():
    sid = MUSE_SHEET_TEMPLATE_ID
    assert fetch_muse_sheet_rows("bad")["ok"] is False

    def _mock(code, *, body=b"", url="https://docs.google.com/spreadsheets/d/x"):
        return lambda _u, timeout=20: SimpleNamespace(status_code=code, content=body, text="", url=url)

    assert fetch_muse_sheet_rows(sid, http_get=_mock(403))["ok"] is False
    assert "无权" in fetch_muse_sheet_rows(sid, http_get=_mock(401))["error"]
    assert "无权" in fetch_muse_sheet_rows(sid, http_get=_mock(200, url="https://accounts.google.com/ServiceLogin"))["error"]
    assert "不存在" in fetch_muse_sheet_rows(sid, "不存在的分页", http_get=_mock(400))["error"]
    assert "未找到" in fetch_muse_sheet_rows(sid, http_get=_mock(404))["error"]
    assert fetch_muse_sheet_rows(sid, http_get=_mock(500))["ok"] is False

    payload = _make_csv([_row(task_id="T01::SEG01::R1", status="已完成", video="https://example.com/v.mp4")]).encode("utf-8")
    ok = fetch_muse_sheet_rows(sid, "故事视频", http_get=_mock(200, body=payload))
    assert ok["ok"] is True and len(ok["rows"]) == 1 and ok["rows"][0]["status"] == "done"
    print("PASS - Test 3: fetch_muse_sheet_rows HTTP 200/400/401/403/404/500 & login redirect")


def test_4_status_manifest_rework_and_download():
    with tempfile.TemporaryDirectory() as tmp:
        pdir = Path(tmp) / "故事A"
        seg1_dir = pdir / "01_SEG01"
        seg1_dir.mkdir(parents=True)
        seg2_dir = pdir / "02_SEG02"
        seg2_dir.mkdir(parents=True)
        img1 = seg1_dir / "kf1.png"
        img2 = seg1_dir / "kf2.png"
        img3 = seg1_dir / "kf3.png"
        img4 = seg1_dir / "kf4.png"
        img5 = seg1_dir / "kf5.png"
        img6 = seg1_dir / "kf6.png"
        for im in (img1, img2, img3, img4, img5, img6):
            im.write_bytes(b"\x89PNG\r\n\x1a\n" + b"0" * 64)

        def _make_proj(s1_completed=False, s1_imgs=None, s1_prompt="测试提示词 @image1"):
            imgs = [str(img1), str(img2), str(img3), str(img4), str(img5)] if s1_imgs is None else s1_imgs
            return {
                "name": "故事A",
                "dir": str(pdir),
                "meta": {"task_id": "T99"},
                "segments": [
                    {
                        "index": 1,
                        "name": "SEG01",
                        "clean_stem": "SEG01",
                        "platform": STORY_PLATFORM_MUSE,
                        "duration": 10,
                        "completed": s1_completed,
                        "video_path": str(pdir / "videos" / "SEG01.mp4") if s1_completed else "",
                        "target_video_path": str(pdir / "videos" / "SEG01.mp4"),
                        "images": imgs,
                        "prompt": s1_prompt,
                    },
                    {
                        "index": 2,
                        "name": "SEG02",
                        "clean_stem": "SEG02",
                        "platform": STORY_PLATFORM_FLOW,
                        "duration": 8,
                        "completed": False,
                        "target_video_path": str(pdir / "videos" / "SEG02.mp4"),
                        "images": [str(img1)],
                        "prompt": "flow seg",
                    },
                ],
            }

        # 5 images is valid (recommended 1~5, max 5) with no error/warning/advisory
        c5 = validate_segment_engine_constraints(STORY_PLATFORM_MUSE, 10, 5)
        assert c5["ok"] is True and not c5["warning"] and not c5["advisory"], c5
        c6 = validate_segment_engine_constraints(STORY_PLATFORM_MUSE, 10, 6)
        assert c6["ok"] is False and c6["code"] == "over_muse_max", c6
        assert MUSE_MIN_DURATION == MUSE_MAX_DURATION == MUSE_DEFAULT_DURATION == 10
        assert MUSE_MAX_REF_IMAGES == 5

        # Manifest rejects >5 images or empty prompt
        p_bad_img = _make_proj(s1_imgs=[str(img1), str(img2), str(img3), str(img4), str(img5), str(img6)])
        m_bad_img = build_submission_manifest(p_bad_img, [], sheet_id=MUSE_SHEET_TEMPLATE_ID, write_file=False)
        assert not m_bad_img["items"] and len(m_bad_img["skipped_invalid"]) == 1

        p_bad_txt = _make_proj(s1_prompt="   ")
        m_bad_txt = build_submission_manifest(p_bad_txt, [], sheet_id=MUSE_SHEET_TEMPLATE_ID, write_file=False)
        assert not m_bad_txt["items"] and len(m_bad_txt["skipped_invalid"]) == 1

        # Initial R1 manifest writes _muse_sheet_submit.json
        proj = _make_proj()
        m1 = build_submission_manifest(proj, [], sheet_id=MUSE_SHEET_TEMPLATE_ID, drive_root_id="ROOT1234567890", default_model="Muse-New")
        assert len(m1["items"]) == 1
        assert m1["manifest"]["assign_mode"] == "auto_assign"
        m1_pool = build_submission_manifest(proj, [], sheet_id=MUSE_SHEET_TEMPLATE_ID, assign_mode="open_pool", write_file=False)
        assert m1_pool["manifest"]["assign_mode"] == "open_pool"
        it1 = m1["items"][0]
        assert it1["task_id"] == "T99::SEG01::R1" and it1["round"] == 1 and it1["model_name"] == "Muse-New"
        assert "@image5 = kf5.png" in it1["image_order_text"]
        assert (pdir / SUBMIT_MANIFEST_FILENAME).is_file()

        # Pending row -> dedup skips it
        folder_u = "https://drive.google.com/drive/folders/1FolderAAAA111122223333"
        rows_pending = parse_muse_sheet_csv(_make_csv([_row(task_id="T99::SEG01::R1", proj="故事A", seg="SEG01", folder=folder_u, status="待领取")]))["rows"]
        assert compute_project_muse_status(proj, rows_pending)["SEG01"]["ui_state"] == "pending"
        m_dup = build_submission_manifest(proj, rows_pending, sheet_id=MUSE_SHEET_TEMPLATE_ID, write_file=False)
        assert not m_dup["items"] and m_dup["skipped_active"] == ["SEG01"]

        # Done without link -> done_no_link
        rows_nolink = parse_muse_sheet_csv(_make_csv([_row(task_id="T99::SEG01::R1", proj="故事A", seg="SEG01", status="已完成", video="")]))["rows"]
        assert compute_project_muse_status(proj, rows_nolink)["SEG01"]["ui_state"] == "done_no_link"

        # Done with link -> ready_to_download
        v1_url = "https://drive.google.com/file/d/1VidFileAAA111222333/view?usp=sharing"
        rows_done = parse_muse_sheet_csv(_make_csv([_row(task_id="T99::SEG01::R1", proj="故事A", seg="SEG01", folder=folder_u, status="已完成", assignee="小王", video=v1_url)]))["rows"]
        assert compute_project_muse_status(proj, rows_done)["SEG01"]["ui_state"] == "ready_to_download"
        counts = summarize_muse_projects([proj], rows_done)
        assert counts["total_muse"] == 1 and counts["ready_to_download"] == 1

        # Download rejects HTML, tiny file, and invalid probe
        seg = proj["segments"][0]
        def _dl_bytes(data: bytes, name="out.mp4"):
            def _fn(_url, tmp_d: Path):
                f = tmp_d / name
                f.write_bytes(data)
                return f, ""
            return _fn

        r_html = download_muse_segment_video(pdir, seg, v1_url, downloader_fn=_dl_bytes(b"<!DOCTYPE html><html>" + b"x" * MIN_VALID_VIDEO_BYTES))
        assert not r_html["ok"] and "HTML" in r_html["error"]
        r_small = download_muse_segment_video(pdir, seg, v1_url, downloader_fn=_dl_bytes(b"\x00" * 1024))
        assert not r_small["ok"] and "过小" in r_small["error"]
        r_badprobe = download_muse_segment_video(
            pdir, seg, v1_url,
            downloader_fn=_dl_bytes(b"\x00\x00\x00\x18ftypmp42" + b"A" * MIN_VALID_VIDEO_BYTES),
            probe_fn=lambda _p: {"valid": False},
        )
        assert not r_badprobe["ok"] and "完整性" in r_badprobe["error"]

        # Download succeeds -> saved to videos/SEG01.mp4 & tracker written
        ok_bytes_1 = b"\x00\x00\x00\x18ftypmp42" + b"1" * MIN_VALID_VIDEO_BYTES
        r_ok1 = download_muse_segment_video(
            pdir, seg, v1_url, task_id="T99::SEG01::R1", round_no=1,
            downloader_fn=_dl_bytes(ok_bytes_1),
            probe_fn=lambda _p: {"valid": True, "duration": 10.0, "width": 720, "height": 1280},
        )
        assert r_ok1["ok"] is True and not r_ok1["backed_up_to"]
        assert (pdir / "videos" / "SEG01.mp4").read_bytes() == ok_bytes_1
        tr = load_download_tracker(pdir)
        assert tr["SEG01"]["task_id"] == "T99::SEG01::R1" and (pdir / DOWNLOAD_TRACKER_FILENAME).is_file()

        # After download + completed=True -> ui_state == downloaded
        proj_done = _make_proj(s1_completed=True)
        assert compute_project_muse_status(proj_done, rows_done)["SEG01"]["ui_state"] == "downloaded"

        # Rework with UNCHANGED images -> bumps R2, sets supersede_task_id, reuses folder_url
        m_rw = build_submission_manifest(
            proj_done, rows_done,
            sheet_id=MUSE_SHEET_TEMPLATE_ID,
            include_rework=True,
            global_notes="无字幕",
            review_notes_map={"SEG01": "人物眼神再坚定些"},
            write_file=False,
        )
        assert len(m_rw["items"]) == 1
        it2 = m_rw["items"][0]
        assert it2["task_id"] == "T99::SEG01::R2" and it2["round"] == 2
        assert it2["supersede_task_id"] == "T99::SEG01::R1"
        assert it2["reuse_folder_url"] == folder_u
        assert "人物眼神再坚定些" in it2["notes"] and "无字幕" in it2["notes"]

        # Rework with CHANGED image -> clears reuse_folder_url
        img1.write_bytes(b"\x89PNG\r\n\x1a\n" + b"NEW_DATA" * 30)
        m_rw2 = build_submission_manifest(proj_done, rows_done, sheet_id=MUSE_SHEET_TEMPLATE_ID, include_rework=True, write_file=False)
        assert m_rw2["items"][0]["reuse_folder_url"] == ""

        # R1 marked void + R2 done with new URL -> ready_to_download -> download backs up R1 to videos/返修/
        v2_url = "https://drive.google.com/file/d/1VidFileBBB444555666/view"
        rows_r2 = parse_muse_sheet_csv(_make_csv([
            _row(task_id="T99::SEG01::R1", proj="故事A", seg="SEG01", rnd="R1", status="已作废（返修替换）", video=v1_url),
            _row(task_id="T99::SEG01::R2", proj="故事A", seg="SEG01", rnd="R2", status="已完成", video=v2_url),
        ]))["rows"]
        assert compute_project_muse_status(proj_done, rows_r2)["SEG01"]["ui_state"] == "ready_to_download"

        ok_bytes_2 = b"\x00\x00\x00\x18ftypmp42" + b"2" * MIN_VALID_VIDEO_BYTES
        r_ok2 = download_muse_segment_video(
            pdir, proj_done["segments"][0], v2_url, task_id="T99::SEG01::R2", round_no=2,
            downloader_fn=_dl_bytes(ok_bytes_2),
            probe_fn=lambda _p: {"valid": True, "duration": 10.0, "width": 720, "height": 1280},
        )
        assert r_ok2["ok"] is True and r_ok2["backed_up_to"]
        bk_path = Path(r_ok2["backed_up_to"])
        assert bk_path.is_file() and bk_path.parent.name == "返修"
        assert bk_path.read_bytes() == ok_bytes_1
        assert (pdir / "videos" / "SEG01.mp4").read_bytes() == ok_bytes_2

        # In-place rework on the SAME task_id (01-T000006-... style) filling 修改/重做视频链接 -> MUST trigger ready_to_download!
        rows_inplace_v1 = parse_muse_sheet_csv(_make_csv([
            _row(task_id="01-T000006-Demo", proj="T000006-Demo", status="已完成", video="https://drive.google.com/file/d/1V1FILEAAAA1111/view"),
        ]))["rows"]
        p_classic = {
            "name": "T000006-Demo",
            "dir": str(pdir),
            "meta": {"task_id": "T000006-Demo"},
            "segments": [{
                "index": 1, "name": "EP01_SC01_SEG01", "clean_stem": "SEG01",
                "platform": STORY_PLATFORM_MUSE, "duration": 10,
                "completed": True, "video_path": str(pdir / "videos" / "SEG01.mp4"),
                "target_video_path": str(pdir / "videos" / "SEG01.mp4"),
                "images": [str(img1)], "prompt": "p",
            }],
        }
        # Record v1 as already downloaded
        download_muse_segment_video(
            pdir, p_classic["segments"][0], "https://drive.google.com/file/d/1V1FILEAAAA1111/view",
            task_id="01-T000006-Demo", round_no=1,
            downloader_fn=_dl_bytes(ok_bytes_1),
            probe_fn=lambda _p: {"valid": True, "duration": 10.0, "width": 720, "height": 1280},
        )
        assert compute_project_muse_status(p_classic, rows_inplace_v1)["EP01_SC01_SEG01"]["ui_state"] == "downloaded"
        # Same task_id, marked 待修改 with old K -> rework (NOT ready_to_download)
        rows_inplace_rw = parse_muse_sheet_csv(_make_csv([
            _row(task_id="01-T000006-Demo", proj="T000006-Demo", status="待修改", qc_status="不合格", video="https://drive.google.com/file/d/1V1FILEAAAA1111/view"),
        ]))["rows"]
        assert compute_project_muse_status(p_classic, rows_inplace_rw)["EP01_SC01_SEG01"]["ui_state"] == "rework"
        # Same task_id, marked 已修改 with NEW N (修改/重做视频链接) -> ready_to_download with v2 URL!
        rows_inplace_v2 = parse_muse_sheet_csv(_make_csv([
            _row(task_id="01-T000006-Demo", proj="T000006-Demo", status="已修改", video="https://drive.google.com/file/d/1V1FILEAAAA1111/view", rework_video="https://drive.google.com/file/d/1V2FILEBBBB2222/view"),
        ]))["rows"]
        st_v2 = compute_project_muse_status(p_classic, rows_inplace_v2)["EP01_SC01_SEG01"]
        assert st_v2["ui_state"] == "ready_to_download" and "1V2FILEBBBB2222" in st_v2["video_url"]
    print("PASS - Test 4: Status, dedup, rework R+1, in-place N-col rework, fingerprint reuse & non-overwriting backup")


def test_5_prompt_config_and_tab_smoke(app: QApplication):
    # Stage prompt & metadata
    assert STAGE_MUSE_SHEET_SUBMIT in STAGE_META
    prompt = build_stage_prompt(
        STAGE_MUSE_SHEET_SUBMIT,
        {
            "project_name": "故事A",
            "project_dir": "D:/tmp/故事A",
            "manifest_path": "D:/tmp/故事A/_muse_sheet_submit.json",
            "result_path": "D:/tmp/故事A/_muse_sheet_result.json",
            "sheet_id": MUSE_SHEET_TEMPLATE_ID,
            "sheet_tab": "故事视频",
            "drive_root_id": "ROOT1234567890",
            "item_count": 2,
        },
    )
    assert "gsheets" in prompt and "gdrive" in prompt
    assert MUSE_SHEET_TEMPLATE_ID in prompt and "已作废（返修替换）" in prompt
    assert "gdrive mutate upload" in prompt and "重要通知" in prompt and "副组长" in prompt and "人员表" in prompt
    assert "auto_assign" in prompt

    prompt_pool = build_stage_prompt(
        STAGE_MUSE_SHEET_SUBMIT,
        {
            "project_name": "故事A's",
            "project_dir": "D:/tmp/故事A's",
            "manifest_path": "D:/tmp/故事A's/_muse_sheet_submit.json",
            "sheet_id": MUSE_SHEET_TEMPLATE_ID,
            "sheet_tab": "故事视频",
            "drive_root_id": "ROOT1234567890",
            "assign_mode": "open_pool",
            "item_count": 1,
        },
    )
    assert "open_pool" in prompt_pool and "故事A''s" in prompt_pool

    # Validate generated PowerShell 5.1 batch upload snippet has zero AST parse errors
    import subprocess
    ps_code = build_batch_upload_ps1_snippet(
        "D:/tmp/故事A's/_muse_sheet_submit.json",
        "D:/tmp/故事A's/.muse_sync_tmp/skip_ids.json",
        "D:/tmp/故事A's/.muse_sync_tmp/upload_map.json",
    )
    assert "gdrive mutate upload" in ps_code and "gdrive mutate mkdir" in ps_code and "gdrive readonly ls" in ps_code
    with tempfile.NamedTemporaryFile("w", suffix=".ps1", delete=False, encoding="utf-8") as tf:
        tf.write(ps_code)
        tf_path = tf.name
    try:
        chk = subprocess.run(
            [
                "powershell", "-NoProfile", "-Command",
                f"$e=$null;$t=$null;[void][System.Management.Automation.Language.Parser]::ParseFile('{tf_path}',[ref]$t,[ref]$e);if($e){{$e|ForEach-Object{{Write-Error $_.Message}};exit 1}};Write-Host 'PS_AST_OK'",
            ],
            capture_output=True, text=True, timeout=20,
        )
        assert chk.returncode == 0 and "PS_AST_OK" in chk.stdout, (chk.returncode, chk.stdout, chk.stderr)
    finally:
        Path(tf_path).unlink(missing_ok=True)

    with tempfile.TemporaryDirectory() as tmp:
        # ConfigManager round-trip
        cm = ConfigManager(workspace_dir=tmp)
        assert cm.muse_sheet_tab == DEFAULT_MUSE_SHEET_TAB
        assert cm.muse_sheet_auto_poll is False
        cm.muse_sheet_url = MUSE_SHEET_TEMPLATE_URL
        cm.muse_sheet_tab = "自定义分页"
        cm.muse_drive_root_url = "https://drive.google.com/drive/folders/1AbCdEfGhIjKlMnOpQrStUvWxYz"
        cm.muse_default_model = "Muse-V2"
        cm.muse_sheet_auto_poll = True
        cm.muse_sheet_poll_minutes = 7
        cm.save()

        cm2 = ConfigManager(workspace_dir=tmp)
        assert cm2.muse_sheet_url == MUSE_SHEET_TEMPLATE_URL
        assert cm2.muse_sheet_tab == "自定义分页"
        assert cm2.muse_drive_root_url.endswith("1AbCdEfGhIjKlMnOpQrStUvWxYz")
        assert cm2.muse_default_model == "Muse-V2"
        assert cm2.muse_sheet_auto_poll is True
        assert cm2.muse_sheet_poll_minutes == 7

        # StoryVideoTabWidget smoke + on_muse_convert_failed_flow
        from models.story_project_model import load_project_meta
        from views.story_video_tab import StoryVideoTabWidget
        from views.unified_settings_dialog import UnifiedSettingsDialog

        sroot = Path(tmp) / "stories"
        pdir = sroot / "P_Smoke"
        (pdir / "01_seg_flow_fail").mkdir(parents=True)
        (pdir / "01_seg_flow_fail" / "prompt.txt").write_text("flow fail prompt", encoding="utf-8")
        (pdir / "02_seg_flow_ok").mkdir(parents=True)
        (pdir / "02_seg_flow_ok" / "prompt.txt").write_text("flow ok prompt", encoding="utf-8")
        set_story_segment_engine(pdir, "01_seg_flow_fail", STORY_PLATFORM_FLOW)
        set_story_segment_engine(pdir, "02_seg_flow_ok", STORY_PLATFORM_FLOW)

        cm_tab = ConfigManager(workspace_dir=tmp)
        cm_tab.story_root_dir = str(sroot)
        ps = MagicMock()
        ps.get_connected_clients.return_value = []
        mw = MagicMock()
        mw.browser_manager_model = MagicMock()
        mw.browser_manager_tab = MagicMock()
        tab = StoryVideoTabWidget(ps, cm_tab, mw)
        tab.reload_story_projects()
        app.processEvents()

        assert hasattr(tab, "frame_muse_sheet_bar")
        seg_tab_widget = tab.right_tabs.widget(0)
        hosted_tab_widget = tab.right_tabs.widget(1)
        assert seg_tab_widget.isAncestorOf(tab.frame_muse_sheet_bar), "Muse toolbar must live in 分镜与提示词 (tab 0)"
        assert not hosted_tab_widget.isAncestorOf(tab.frame_muse_sheet_bar), "Muse toolbar must NOT live in 多引擎托管 (tab 1)"
        assert hasattr(tab, "btn_muse_submit") and tab.btn_muse_submit.menu() is not None
        assert hasattr(tab, "btn_muse_refresh") and hasattr(tab, "btn_muse_download")
        assert hasattr(tab, "btn_muse_open_sheet") and hasattr(tab, "btn_muse_prompts")
        assert callable(tab.on_muse_open_prompts)
        assert not hasattr(tab, "btn_muse_convert_flow_fail"), "Flow失败转Muse button must be removed"
        assert not hasattr(tab, "btn_seg_submit_muse"), "Duplicate quick submit Muse button must be removed"
        assert not hasattr(tab, "on_muse_convert_failed_flow"), "Unused Flow失败转Muse handler must be removed"
        assert tab._muse_sheet_poll_timer.isActive() is True

        # Ensure starting/stopping RH cruise does NOT kill _muse_sheet_poll_timer (regression for duplicate edit)
        tab.stop_rh_cruise()
        assert tab._muse_sheet_poll_timer.isActive() is True

        cb0 = tab.tbl_segments.cellWidget(0, 2)
        assert cb0.itemData(0) == STORY_PLATFORM_MUSE
        assert cb0.itemData(1) == "flow:VIDEO_REFERENCES"
        assert cb0.itemData(2) == STORY_PLATFORM_FLOW

        # UnifiedSettingsDialog round-trip for 2.2 Muse Sheet fields
        mw_stub = SimpleNamespace(
            config_manager=cm_tab,
            story_video_tab=tab,
            video_gen_tab=None,
            gpt_image_tab=None,
            batch_generate_tab=None,
        )
        sdlg = UnifiedSettingsDialog(mw_stub)
        assert sdlg.edt_muse_sheet_tab.text() == "自定义分页"
        sdlg.edt_muse_sheet_tab.setText("故事视频_新")
        sdlg.spn_muse_poll_min.setValue(9)
        sdlg.chk_muse_auto_poll.setChecked(False)
        sdlg.save_all_settings()
        sdlg.close()
        assert cm_tab.muse_sheet_tab == "故事视频_新"
        assert cm_tab.muse_sheet_poll_minutes == 9
        assert cm_tab.muse_sheet_auto_poll is False
        assert tab._muse_sheet_poll_timer.isActive() is False

        tab.cleanup()
        assert tab._muse_sheet_poll_timer.isActive() is False
        tab.close()
    print("PASS - Test 5: Stage prompt, ConfigManager round-trip & StoryVideoTabWidget smoke")


def test_6_builtin_prompt_templates_and_dialog(app: QApplication):
    from services.muse_prompt_templates import MUSE_PROMPT_TEMPLATES, render_muse_prompt
    from views.muse_prompts_dialog import MusePromptsDialog

    keys = [t.key for t in MUSE_PROMPT_TEMPLATES]
    assert keys == ["onboarding", "daily_work", "vice_lead_patrol", "feedback", "lead_patrol"]

    # Empty config -> keeps explicit placeholders
    p_empty = render_muse_prompt("onboarding")
    assert "请先替换为你的 Google 表格链接" in p_empty
    assert "人员表" in p_empty and "授权与测试" in p_empty and "业务学习打卡" in p_empty and "反馈板" in p_empty

    # Populated config -> substitutes URLs, tab, member name, patrol minutes
    p_full = render_muse_prompt(
        "onboarding",
        sheet_url=MUSE_SHEET_TEMPLATE_URL,
        sheet_tab="我的故事表",
        ref_drive_url="1AbCdEfGhIjKlMnOpQrStUvWxYz012345",
        output_drive_url="https://drive.google.com/drive/folders/1ZyXwVuTsRqPoNmLkJiHgFeDcBa987654?usp=sharing",
        member_name="Muse-08",
        patrol_minutes=45,
    )
    assert f"https://docs.google.com/spreadsheets/d/{MUSE_SHEET_TEMPLATE_ID}/edit" in p_full
    assert "我的故事表" in p_full
    assert "1AbCdEfGhIjKlMnOpQrStUvWxYz012345" in p_full
    assert "1ZyXwVuTsRqPoNmLkJiHgFeDcBa987654" in p_full
    assert "Muse-08" in p_full
    assert "45 分钟" in p_full

    for k in keys:
        rendered = render_muse_prompt(k, sheet_url=MUSE_SHEET_TEMPLATE_URL)
        assert MUSE_SHEET_TEMPLATE_ID in rendered and len(rendered) > 300

    # Dialog offscreen smoke + live preview update
    cm_stub = SimpleNamespace(
        muse_sheet_url=MUSE_SHEET_TEMPLATE_URL,
        muse_sheet_tab="故事视频",
        muse_drive_root_url="1AbCdEfGhIjKlMnOpQrStUvWxYz012345",
    )
    p_vl = render_muse_prompt("vice_lead_patrol", sheet_url=MUSE_SHEET_TEMPLATE_URL, sheet_tab="故事视频", member_name="副组长A", patrol_minutes=15)
    assert "副组长A" in p_vl and "15 分钟" in p_vl and "最多换 2 位不同成员" in p_vl and "60 分钟" in p_vl

    dlg = MusePromptsDialog(cm_stub, initial_key="feedback")
    app.processEvents()
    assert dlg.tabs.currentIndex() == 3
    assert MUSE_SHEET_TEMPLATE_ID in dlg._editors["onboarding"].toPlainText()
    dlg.edt_member_name.setText("Muse-99")
    dlg.edt_sheet_tab.setText("自定义故事")
    app.processEvents()
    assert "Muse-99" in dlg._editors["onboarding"].toPlainText()
    assert "自定义故事" in dlg._editors["daily_work"].toPlainText()
    dlg._copy_template("onboarding")
    assert "Muse-99" in (QApplication.clipboard().text() or "")
    dlg.close()
    print("PASS - Test 6: Built-in Muse prompt templates & MusePromptsDialog live substitution")


def test_7_gviz_headers_fallback_zwsp_and_review_badge_preserve(app: QApplication):
    from services.muse_sheet_service import _looks_like_merged_gviz_header, _norm_header
    from views.story_video_tab import StoryVideoTabWidget

    # 1) Zero-width character cleanup in header matching
    assert _norm_header("进\u200b度\u2060") == "进度"
    zwsp_csv = _make_csv(
        [_row(task_id="T01::SEG01::R1", proj="P1", status="进行中（接力补位）", video="")],
        header=[("进\u200b度" if h == "进度" else h) for h in MUSE_SHEET_HEADERS],
    )
    zwsp_parsed = parse_muse_sheet_csv(zwsp_csv, tab_name="故事分镜任务")
    assert zwsp_parsed["ok"] is True and zwsp_parsed["rows"][0]["status"] == "running"

    # 2) Detect merged gviz header symptom (real-world bug without headers=1)
    bad_headers = list(MUSE_SHEET_HEADERS)
    bad_headers[0] = "子任务编号 T000100-童真-硬汉抢摊换新车::EP01_SC01_SEG01::R1 T000099-童真::R1"
    bad_headers[9] = "进度 失败(需组长改词/介入)：视频生成安全检查 已完成 已完成 已完成"
    bad_csv = _make_csv(
        [_row(task_id="T000091::SEG01::R1", proj="T000091", status="", video="https://drive.google.com/file/d/abc123456789/view")],
        header=bad_headers,
    )
    bad_parsed = parse_muse_sheet_csv(bad_csv, tab_name="故事分镜任务")
    assert _looks_like_merged_gviz_header(bad_parsed["headers"], bad_parsed["col_map"]) is True

    # Normal headers must NOT trigger fallback
    good_csv = _make_csv([_row(task_id="T000099::SEG01::R1", proj="T000099", status="已完成", video="https://drive.google.com/file/d/abc123456789/view")])
    good_parsed = parse_muse_sheet_csv(good_csv, tab_name="故事分镜任务")
    assert _looks_like_merged_gviz_header(good_parsed["headers"], good_parsed["col_map"]) is False

    # 3) fetch_muse_sheet_rows automatically falls back to export?format=csv&gid=... when gviz merges headers
    sid = MUSE_SHEET_TEMPLATE_ID
    calls: list[str] = []

    def _fake_get(url: str, **kwargs):
        calls.append(url)
        if "gviz/tq" in url:
            return SimpleNamespace(status_code=200, url=url, content=bad_csv.encode("utf-8"))
        if "/htmlview" in url:
            html = '<script>items.push({name: "故事分镜任务", gid: "1620277409"});</script>'
            return SimpleNamespace(status_code=200, url=url, text=html, content=html.encode("utf-8"))
        if "/export?format=csv&gid=1620277409" in url:
            return SimpleNamespace(status_code=200, url=url, content=good_csv.encode("utf-8"))
        return SimpleNamespace(status_code=404, url=url, content=b"")

    with patch("requests.get", side_effect=_fake_get):
        fb_res = fetch_muse_sheet_rows(sid, "故事分镜任务")
    assert fb_res["ok"] is True
    assert len(fb_res["rows"]) == 1 and fb_res["rows"][0]["task_id"] == "T000099::SEG01::R1"
    assert any("headers=1" in u for u in calls)
    assert any("/export?format=csv&gid=1620277409" in u for u in calls)

    # 4) _refresh_current_project_review_badges must preserve Muse sheet status badge
    with tempfile.TemporaryDirectory() as tmp:
        cm = ConfigManager(tmp)
        cm.muse_sheet_url = MUSE_SHEET_TEMPLATE_URL
        cm.muse_sheet_tab = "故事分镜任务"
        tab = StoryVideoTabWidget(None, cm)
        try:
            proj = {
                "name": "T000099-童真-拾金守信十五年-2026-12-19",
                "dir": tmp,
                "meta": {},
                "outline": "",
                "completed_segments": 0,
                "total_segments": 2,
                "merged_video_path": "",
                "segments": [
                    {"name": "EP01_SC01_SEG01_0-10s", "index": 1, "dir": tmp, "platform": "muse", "duration": 10, "completed": False, "images": [], "prompt": "p"},
                    {"name": "EP01_SC01_SEG02_10-20s", "index": 2, "dir": tmp, "platform": "muse", "duration": 10, "completed": False, "images": [], "prompt": "p"},
                ],
            }
            tab.projects = [proj]
            tab.current_project = proj
            rows = parse_muse_sheet_csv(
                _make_csv([
                    _row(task_id="T000099-童真-拾金守信十五年-2026-12-19::EP01_SC01_SEG01_0-10s::R1", proj="T000099-童真-拾金守信十五年-2026-12-19", status="已完成", video="https://drive.google.com/file/d/abc123456789/view"),
                    _row(task_id="T000099-童真-拾金守信十五年-2026-12-19::EP01_SC01_SEG02_10-20s::R1", proj="T000099-童真-拾金守信十五年-2026-12-19", assignee="苦力-73", status="进行中（接力补位）", video=""),
                ]),
                tab_name="故事分镜任务",
            )["rows"]
            tab._on_muse_sheet_fetched({"ok": True, "rows": rows, "tab_name": "故事分镜任务", "fetched_at": "23:30:17"})
            assert "表已出片" in tab.tbl_segments.item(0, 5).text()
            assert "表进行中" in tab.tbl_segments.item(1, 5).text()
            # Trigger lightweight review badge refresh — must NOT wipe Muse badges back to 待生成
            tab._refresh_current_project_review_badges(edit_notes={})
            assert "表已出片" in tab.tbl_segments.item(0, 5).text()
            assert "表进行中" in tab.tbl_segments.item(1, 5).text()
        finally:
            tab.close()

    print("PASS - Test 7: gviz headers=1, merged-header gid CSV fallback, ZWSP header cleanup & review badge preserve")


def main():
    app = QApplication.instance() or QApplication(sys.argv)
    test_1_url_extractors_and_ids()
    test_2_csv_parsing_and_status_normalization()
    test_3_fetch_http_error_handling()
    test_4_status_manifest_rework_and_download()
    test_5_prompt_config_and_tab_smoke(app)
    test_6_builtin_prompt_templates_and_dialog(app)
    test_7_gviz_headers_fallback_zwsp_and_review_badge_preserve(app)
    print("\nALL MUSE SHEET SYNC TESTS PASSED.")


if __name__ == "__main__":
    main()
