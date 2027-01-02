# -*- coding: utf-8 -*-
"""
Unit & headless integration tests for Muse Mode B2 (极速快派 / v2.1.70):
1. BrowserManagerModel unique `muse_name` CRUD, duplicate blocking & two-way cooldown sync.
2. services/muse_async_dispatch_service.py (R2 key/HMAC signing, CSV parsing, reconciliation,
   1:1 pairing, prompt generation, UTF-8 BOM skeleton script, R2 direct download + backup/dedup).
3. extension/injects/muse-ui.js via Node.js vm harness (readMuseAgentName, executeFastAsyncMuseTask,
   Allow button auto-click, nudge send, thread_url cleanup, immediate quota abort).
4. Headless PyQt6 UI smoke tests (RememberMuseIdentityDialog, launch_muse_by_name,
   UnifiedSettingsDialog exclusive R2/Drive toggle, StoryVideoTabWidget 3-mode bar & rolling lock).

Compatible with both `pytest` and direct `python tests/test_muse_fast_dispatch_v2170.py`.
"""
from __future__ import annotations

import inspect
import json
import os
import subprocess
import sys
import tempfile
import time
from pathlib import Path
from unittest import mock

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from models.browser_manager_model import BrowserManagerModel, normalize_muse_name
from services.muse_async_dispatch_service import (
    MUSE_FAST_SHEET_HEADERS,
    build_fast_skeleton_batch_and_ps1,
    build_muse_fast_dispatch_prompt,
    build_r2_object_key,
    compute_project_muse_fast_status,
    pair_segments_to_idle_muse_profiles,
    parse_muse_fast_sheet_csv,
    parse_quota_reset_time,
    reconcile_muse_accounts_from_fast_sheet,
    sign_r2_upload_url,
    summarize_muse_fast_projects,
)
from services.muse_sheet_service import download_muse_segment_video

_QAPP = None


def _ensure_qapp():
    global _QAPP
    from PyQt6.QtWidgets import QApplication

    app = QApplication.instance()
    if app is None:
        app = QApplication([])
    _QAPP = app
    return app


def _make_bm_with_profiles(tmp_dir: Path, profiles: list[dict]) -> BrowserManagerModel:
    bm = BrowserManagerModel(tmp_dir)
    bm.profiles = [dict(p) for p in profiles]
    bm._rebuild_indexes()
    bm.save()
    return bm


def _make_valid_mp4_bytes(size: int = 128 * 1024) -> bytes:
    # Minimal ftyp header padded to exceed MIN_VALID_VIDEO_BYTES
    header = b"\x00\x00\x00\x18ftypisom\x00\x00\x02\x00isomiso2mp41"
    return header + b"\x00" * max(0, size - len(header))


# ─────────────────────────────────────────────────────────────
# 1. BrowserManagerModel unique muse_name & cooldown sync
# ─────────────────────────────────────────────────────────────

def test_browser_manager_muse_name_uniqueness_and_persistence():
    assert normalize_muse_name("  Muse-01  ") == "Muse-01"
    assert normalize_muse_name("  Videostaff   LD ") == "Videostaff LD"

    with tempfile.TemporaryDirectory() as td:
        tmp = Path(td)
        bm = _make_bm_with_profiles(
            tmp,
            [
                {"id": "p1", "display_name": "P1", "profile_dir": "Profile 1", "enabled": True, "group": "Muse分组"},
                {"id": "p2", "display_name": "P2", "profile_dir": "Profile 2", "enabled": True, "group": "Muse分组"},
            ],
        )

        ok1, val1 = bm.set_profile_muse_name("p1", "  Muse-Alpha  ")
        assert ok1 is True and val1 == "Muse-Alpha"
        assert bm.get_profile_by_muse_name("muse-alpha")["id"] == "p1"
        assert bm.get_profile_by_muse_name("  MUSE-ALPHA ")["id"] == "p1"

        # Case-insensitive duplicate on a different profile must be rejected
        dup = bm.find_duplicate_muse_name("muse-alpha", exclude_profile_id="p2")
        assert dup is not None and dup["id"] == "p1"
        ok_dup, msg_dup = bm.set_profile_muse_name("p2", "MUSE-ALPHA")
        assert ok_dup is False and "已被" in msg_dup

        # update_profile_fields also rejects duplicate muse_name
        try:
            bm.update_profile_fields("p2", muse_name="muse-alpha")
            raise AssertionError("Expected ValueError for duplicate muse_name")
        except ValueError as exc:
            assert "已被" in str(exc)

        # Own profile can keep/update casing of its own muse_name
        ok_self, _ = bm.set_profile_muse_name("p1", "Muse-Alpha")
        assert ok_self is True

        # Assign unique name to p2 and reload fresh model from disk
        ok2, val2 = bm.set_profile_muse_name("p2", "Muse-Beta")
        assert ok2 is True and val2 == "Muse-Beta"

        bm2 = BrowserManagerModel(tmp)
        assert bm2.get_profile_by_muse_name("muse-alpha")["id"] == "p1"
        assert bm2.get_profile_by_muse_name("MUSE-BETA")["id"] == "p2"

        # Two-way cooldown sync by unique muse_name
        future_ts = time.time() + 3 * 86400
        assert bm2.mark_muse_cooldown_by_name("muse-alpha", until_ts=future_ts, reason="本周额度用完") is True
        assert bm2.is_muse_cooling(bm2.get_profile("p1")) is True
        assert bm2.mark_muse_cooldown_by_name("nonexistent-muse", until_ts=future_ts) is False

        assert bm2.clear_muse_cooldown_by_name("MUSE-ALPHA") is True
        assert bm2.is_muse_available(bm2.get_profile("p1")) is True


# ─────────────────────────────────────────────────────────────
# 2. muse_async_dispatch_service & R2 download
# ─────────────────────────────────────────────────────────────

def test_r2_key_and_hmac_signing_no_secret_leak():
    key = build_r2_object_key("圣经故事_01", "镜03 夜景", "P01::S03::R1", date_str="2027-01-02")
    assert key.startswith("muse/20270102/")
    assert key.endswith(".mp4")
    assert key.isascii() and " " not in key and ".." not in key

    secret = "test_super_secret_hmac_key_should_never_leak_987654"
    now_i = 1800000000
    signed = sign_r2_upload_url(
        "https://flowcue-muse-relay.dedeyu.workers.dev/",
        secret,
        key,
        now_ts=now_i,
    )
    assert signed["object_key"] == key
    assert signed["expires_at"] == now_i + 12 * 3600
    assert signed["ttl_sec"] == 12 * 3600
    assert f"exp={now_i + 12 * 3600}" in signed["upload_url"]
    assert "sig=" in signed["upload_url"]
    assert secret not in json.dumps(signed)


def test_build_muse_fast_dispatch_prompt_exclusive_channels():
    task = {"prompt": "一位老人走在黄昏街道上", "duration": 10, "aspect_ratio": "9:16", "images": ["a.png", "b.png"]}

    p_r2 = build_muse_fast_dispatch_prompt(
        task,
        muse_name="Muse-01",
        task_id="ProjA::S01::R1",
        sheet_url="https://docs.google.com/spreadsheets/d/SHEET123/edit",
        sheet_tab="Muse快派",
        row_number=7,
        cloud_provider="cloudflare_r2",
        r2_upload_url="https://flowcue-muse-relay.dedeyu.workers.dev/u/muse/test.mp4?exp=123&sig=abc",
        drive_output_url="https://drive.google.com/drive/folders/SHOULD_NOT_APPEAR",
    )
    assert "Muse-01" in p_r2
    assert "ProjA::S01::R1" in p_r2
    assert "第 **7** 行" in p_r2
    assert "flowcue-muse-relay.dedeyu.workers.dev/u/muse/test.mp4" in p_r2
    assert "SHOULD_NOT_APPEAR" not in p_r2
    for status_lbl in ("已完成", "失败-受限", "失败-繁忙", "失败-无额度"):
        assert status_lbl in p_r2

    p_drive = build_muse_fast_dispatch_prompt(
        task,
        muse_name="Muse-02",
        task_id="ProjA::S02::R1",
        sheet_url="https://docs.google.com/spreadsheets/d/SHEET123/edit",
        sheet_tab="Muse快派",
        row_number=8,
        cloud_provider="google_drive",
        r2_upload_url="https://should-not-appear.example/u/x.mp4",
        drive_output_url="https://drive.google.com/drive/folders/OUT_FOLDER_999",
    )
    assert "OUT_FOLDER_999" in p_drive
    assert "should-not-appear.example" not in p_drive
    assert "第 **8** 行" in p_drive


def test_parse_muse_fast_sheet_csv_and_reordered_headers():
    # Reordered headers covering all 4 Muse statuses + dispatched + void
    reordered = [
        "状态", "任务ID", "指派Muse", "成品视频链接", "原因详情",
        "额度恢复时间", "所属项目", "分镜名", "派发时间", "对话链接",
    ]
    lines = [
        ",".join(reordered),
        "已完成,P1::S1::R1,Muse-01,https://flowcue-muse-relay.dedeyu.workers.dev/d/a.mp4?exp=1&sig=x,,,P1,S1,2027-01-02 08:00,https://muse.ai/thread/1",
        "失败-受限,P1::S2::R1,Muse-02,,提示词触发审核,,P1,S2,2027-01-02 08:01,",
        "失败-繁忙,P1::S3::R1,Muse-03,,服务器繁忙503,,P1,S3,2027-01-02 08:02,",
        "失败-无额度,P1::S4::R1,Muse-04,,本周额度已用完,2027-01-09 10:30,P1,S4,2027-01-02 08:03,",
        "已派发,P1::S5::R1,Muse-05,,,,P1,S5,2027-01-02 08:10,",
        "已作废(重派),P1::S2::R1,Muse-06,,,,P1,S2,2027-01-02 07:50,",
    ]
    parsed = parse_muse_fast_sheet_csv("\n".join(lines), tab_name="Muse快派")
    assert parsed["ok"] is True
    by_status = [r["status"] for r in parsed["rows"]]
    assert by_status == ["done", "failed_restricted", "failed_busy", "failed_quota", "dispatched", "void"]
    assert parsed["rows"][0]["video_url"].startswith("https://flowcue-muse-relay.dedeyu.workers.dev/d/a.mp4")
    assert parsed["rows"][3]["reset_at"] == "2027-01-09 10:30"


def test_parse_quota_reset_time():
    now_ts = time.mktime((2027, 1, 2, 9, 0, 0, 0, 0, -1))
    ts_explicit, explicit = parse_quota_reset_time("2027-01-09 14:30", now_ts=now_ts, default_days=7)
    assert explicit is True and ts_explicit > now_ts

    ts_unknown, explicit_u = parse_quota_reset_time("未知", now_ts=now_ts, default_days=7)
    assert explicit_u is False
    assert abs(ts_unknown - (now_ts + 7 * 86400.0)) < 2.0

    # Past timestamp parses explicitly and is <= now_ts
    ts_past, explicit_p = parse_quota_reset_time("2026-12-01 08:00", now_ts=now_ts, default_days=7)
    assert explicit_p is True and ts_past < now_ts


def test_reconcile_status_summary_and_pairing():
    now_ts = time.mktime((2027, 1, 2, 10, 0, 0, 0, 0, -1))
    with tempfile.TemporaryDirectory() as td:
        tmp = Path(td)
        bm = _make_bm_with_profiles(
            tmp,
            [
                {"id": "p1", "display_name": "P1", "profile_dir": "Profile 1", "muse_name": "Muse-01", "enabled": True, "group": "Muse分组"},
                {"id": "p2", "display_name": "P2", "profile_dir": "Profile 2", "muse_name": "Muse-02", "enabled": True, "group": "Muse分组"},
                {"id": "p3", "display_name": "P3", "profile_dir": "Profile 3", "muse_name": "Muse-03", "enabled": True, "group": "Muse分组"},
                {"id": "p4", "display_name": "P4", "profile_dir": "Profile 4", "muse_name": "Muse-04", "enabled": True, "group": "Muse分组"},
                {"id": "p5", "display_name": "P5", "profile_dir": "Profile 5", "muse_name": "Muse-05", "enabled": True, "group": "Muse分组"},
                {"id": "p6", "display_name": "P6", "profile_dir": "Profile 6", "muse_name": "", "enabled": True, "group": "Muse分组"},
            ],
        )
        # Pre-cool Muse-01 so `done` clears its cooldown
        bm.mark_muse_cooldown_by_name("Muse-01", until_ts=now_ts + 86400, reason="old")
        assert bm.is_muse_cooling(bm.get_profile("p1"), now_ts=now_ts) is True

        sheet_rows = [
            {"row_number": 2, "task_id": "Proj::S1::R1", "project_name": "Proj", "segment_name": "S1", "round": 1,
             "assigned_muse": "Muse-01", "dispatched_at": "2027-01-02 09:50", "status": "done",
             "video_url": "https://cdn.example/s1.mp4", "video_file_id": "", "reason": "", "reset_at": ""},
            {"row_number": 3, "task_id": "Proj::S2::R1", "project_name": "Proj", "segment_name": "S2", "round": 1,
             "assigned_muse": "Muse-02", "dispatched_at": "2027-01-02 09:55", "status": "dispatched",
             "video_url": "", "video_file_id": "", "reason": "", "reset_at": ""},
            {"row_number": 4, "task_id": "Proj::S3::R1", "project_name": "Proj", "segment_name": "S3", "round": 1,
             "assigned_muse": "Muse-03", "dispatched_at": "2027-01-02 09:00", "status": "dispatched",
             "video_url": "", "video_file_id": "", "reason": "", "reset_at": ""},
            {"row_number": 5, "task_id": "Proj::S4::R1", "project_name": "Proj", "segment_name": "S4", "round": 1,
             "assigned_muse": "Muse-04", "dispatched_at": "2027-01-02 09:40", "status": "failed_quota",
             "video_url": "", "video_file_id": "", "reason": "本周额度已用完", "reset_at": "2027-01-09 10:00"},
            {"row_number": 6, "task_id": "Proj::S5::R1", "project_name": "Proj", "segment_name": "S5", "round": 1,
             "assigned_muse": "Muse-05", "dispatched_at": "2027-01-02 09:42", "status": "failed_restricted",
             "video_url": "", "video_file_id": "", "reason": "提示词受限", "reset_at": ""},
            {"row_number": 7, "task_id": "Proj::S6::R1", "project_name": "Proj", "segment_name": "S6", "round": 1,
             "assigned_muse": "Muse-05", "dispatched_at": "2027-01-02 09:45", "status": "failed_busy",
             "video_url": "", "video_file_id": "", "reason": "服务器繁忙", "reset_at": ""},
        ]

        rec = reconcile_muse_accounts_from_fast_sheet(
            sheet_rows, {}, bm, timeout_minutes=30, now_ts=now_ts,
        )
        assert "muse-02" in rec["busy_accounts"]
        assert "muse-03" not in rec["busy_accounts"]
        assert "Proj::S3::R1" in rec["timed_out_task_ids"]
        assert "Muse-04" in rec["cooled_accounts"]
        assert "Muse-01" in rec["uncooled_accounts"]

        # Verify two-way cooldown sync on bm_model
        assert bm.is_muse_available(bm.get_profile("p1"), now_ts=now_ts) is True
        assert bm.is_muse_cooling(bm.get_profile("p4"), now_ts=now_ts) is True
        # Restricted & busy must NOT cool down Muse-05
        assert bm.is_muse_available(bm.get_profile("p5"), now_ts=now_ts) is True

        # Project status & summary
        proj = {
            "name": "Proj",
            "dir": str(tmp),
            "meta": {},
            "segments": [
                {"name": "S1", "platform": "muse", "completed": False},
                {"name": "S2", "platform": "muse", "completed": False},
                {"name": "S3", "platform": "muse", "completed": False},
                {"name": "S4", "platform": "muse", "completed": False},
                {"name": "S5", "platform": "muse", "completed": False},
                {"name": "S6", "platform": "muse", "completed": False},
            ],
        }
        smap = compute_project_muse_fast_status(proj, sheet_rows, {}, timeout_minutes=30, now_ts=now_ts)
        assert smap["S1"]["ui_state"] == "ready_to_download"
        assert smap["S2"]["ui_state"] == "dispatched"
        assert smap["S3"]["ui_state"] == "timed_out"
        assert smap["S4"]["ui_state"] == "failed_quota"
        assert smap["S5"]["ui_state"] == "failed_restricted"
        assert smap["S6"]["ui_state"] == "failed_busy"

        summ = summarize_muse_fast_projects([proj], sheet_rows, {}, timeout_minutes=30)
        assert summ["total_muse"] == 6
        assert summ["ready_to_download"] == 1
        assert summ["failed_quota"] == 1
        assert summ["failed_restricted"] == 1
        assert summ["failed_busy"] == 1

        # Strict 1:1 pairing: Muse-02 busy, Muse-04 cooling, P6 missing name -> idle = [Muse-01, Muse-03, Muse-05]
        cands = [{"segment_name": f"N{i}"} for i in range(4)]
        pair_res = pair_segments_to_idle_muse_profiles(
            cands, bm.profiles, busy_muse_names=rec["busy_accounts"], bm_model=bm, now_ts=now_ts,
        )
        assert len(pair_res["paired"]) == 3
        assert len(pair_res["unpaired_tasks"]) == 1
        paired_names = [prof["muse_name"] for _t, prof in pair_res["paired"]]
        assert paired_names == ["Muse-01", "Muse-03", "Muse-05"]
        assert len(pair_res["busy_profiles"]) == 1 and pair_res["busy_profiles"][0]["muse_name"] == "Muse-02"
        assert len(pair_res["cooling_or_unlogged"]) == 1 and pair_res["cooling_or_unlogged"][0]["muse_name"] == "Muse-04"
        assert len(pair_res["missing_name"]) == 1 and pair_res["missing_name"][0]["id"] == "p6"


def test_build_fast_skeleton_batch_and_ps1_bom_no_gdrive():
    with tempfile.TemporaryDirectory() as td:
        tmp = Path(td)
        res = build_fast_skeleton_batch_and_ps1(
            [
                {
                    "task_id": "ProjA::S01::R2",
                    "project_name": "ProjA",
                    "segment_name": "S01",
                    "muse_name": "Muse-01",
                    "void_rows": [{"row_number": 3, "task_id": "ProjA::S01::R1"}],
                }
            ],
            sheet_id="SHEET_ID_ABC",
            sheet_tab="Muse快派",
            batch_root_dir=tmp,
            write_files=True,
        )
        ps1_bytes = Path(res["script_path"]).read_bytes()
        assert ps1_bytes.startswith(b"\xef\xbb\xbf"), "PowerShell 5.1 script must be UTF-8 BOM encoded"
        ps1_text = ps1_bytes.decode("utf-8-sig")
        assert "gsheets readonly get" in ps1_text
        assert "gsheets mutate batch" in ps1_text
        assert "row_map" in ps1_text
        assert "gdrive" not in ps1_text.lower()
        assert res["manifest"]["headers"] == list(MUSE_FAST_SHEET_HEADERS)
        assert res["written_count"] == 1
        assert res["voided_count"] == 1


def test_download_muse_segment_video_r2_direct_backup_and_dedup():
    with tempfile.TemporaryDirectory() as td:
        proj_dir = Path(td) / "ProjA"
        proj_dir.mkdir()
        seg = {"name": "S01", "clean_stem": "S01", "video_path": ""}
        r2_url = "https://flowcue-muse-relay.dedeyu.workers.dev/d/muse/20270102/S01.mp4?exp=1800000000&sig=abc"

        def fake_dl(url, tmp_dir):
            out = Path(tmp_dir) / "S01.mp4"
            out.write_bytes(_make_valid_mp4_bytes())
            return out, ""

        def fake_probe(_path):
            return {"valid": True, "duration": 10.0, "width": 720, "height": 1280, "has_video": True}

        r1 = download_muse_segment_video(
            proj_dir, seg, r2_url, task_id="ProjA::S01::R1", round_no=1,
            skip_if_same=True, downloader_fn=fake_dl, probe_fn=fake_probe,
        )
        assert r1["ok"] is True and not r1.get("skipped")
        vp = Path(r1["video_path"])
        assert vp.is_file() and vp.stat().st_size > 100000

        # Same URL + skip_if_same=True -> deduped
        seg["video_path"] = str(vp)
        r_dup = download_muse_segment_video(
            proj_dir, seg, r2_url, task_id="ProjA::S01::R1", round_no=1,
            skip_if_same=True, downloader_fn=fake_dl, probe_fn=fake_probe,
        )
        assert r_dup["ok"] is True and r_dup.get("skipped") is True

        # New URL -> overwrites target while backing up previous video
        r2_url_new = "https://flowcue-muse-relay.dedeyu.workers.dev/d/muse/20270102/S01_R2.mp4?exp=1800000000&sig=def"
        r2 = download_muse_segment_video(
            proj_dir, seg, r2_url_new, task_id="ProjA::S01::R2", round_no=2,
            skip_if_same=True, downloader_fn=fake_dl, probe_fn=fake_probe,
        )
        assert r2["ok"] is True and not r2.get("skipped")
        assert r2.get("backed_up_to") and Path(r2["backed_up_to"]).is_file()


# ─────────────────────────────────────────────────────────────
# 3. extension/injects/muse-ui.js via Node.js vm harness
# ─────────────────────────────────────────────────────────────

def test_muse_ui_js_fast_async_and_agent_name_via_node():
    js_path = (ROOT / "extension" / "injects" / "muse-ui.js").resolve()
    harness = r"""
const fs = require("fs");
const vm = require("vm");
const assert = require("assert");

const src = fs.readFileSync(process.argv[1], "utf8");

function makeHarness({ title, agentText, showAllowBtn, quotaAfterSend }) {
  let fakeNow = 1700000000000;
  let allowClicked = 0;
  const sentTexts = [];
  const locationObj = {
    href: "https://muse.ai/thread/new#fc_pid=prof_1",
    origin: "https://muse.ai",
    hostname: "muse.ai",
    pathname: "/thread/new",
    search: "",
    hash: "#fc_pid=prof_1"
  };

  function makeEl(tag, text, attrs = {}) {
    const el = {
      isConnected: true,
      tagName: String(tag || "DIV").toUpperCase(),
      innerText: text || "",
      textContent: text || "",
      value: "",
      disabled: false,
      isContentEditable: tag === "TEXTAREA",
      children: [],
      style: { setProperty() {}, removeProperty() {}, display: "" },
      classList: { add() {}, remove() {}, contains() { return false; }, toggle() {} },
      getAttribute(k) { return attrs[k] ?? null; },
      setAttribute(k, v) { attrs[k] = String(v); },
      removeAttribute(k) { delete attrs[k]; },
      closest(sel) {
        if (attrs._closestMatch && sel.includes(attrs._closestMatch)) return el;
        return null;
      },
      getBoundingClientRect() { return { width: 120, height: 36, top: 10, left: 10, right: 130, bottom: 46 }; },
      focus() {},
      blur() {},
      click() {
        if (attrs._onClick) attrs._onClick();
      },
      dispatchEvent() { return true; },
      querySelector(sel) { return String(sel || "").startsWith("#muse-") ? makeEl("div") : null; },
      querySelectorAll() { return []; },
      appendChild(c) { this.children.push(c); return c; },
      removeChild(c) { this.children = this.children.filter(x => x !== c); },
      remove() {},
      addEventListener() {},
      removeEventListener() {}
    };
    return el;
  }

  const composer = makeEl("textarea", "", { placeholder: "Ask Muse..." });
  composer.tagName = "TEXTAREA";
  composer.setAttribute("placeholder", "Ask Muse...");

  const sendBtn = makeEl("button", "Send", { "aria-label": "Send message" });
  sendBtn.setAttribute("type", "submit");
  sendBtn.click = () => {
    const txt = String(composer.value || composer.innerText || "").trim();
    sentTexts.push(txt);
    composer.value = "";
    composer.innerText = "";
    locationObj.href = "https://muse.ai/thread/fast-999#fc_pid=prof_1";
    locationObj.pathname = "/thread/fast-999";
    if (quotaAfterSend) {
      bubbles.push(makeEl("div", "你已达到最近 7 天视频生成上限，将于 2027-01-09 10:00 恢复", { "data-message-role": "assistant" }));
    }
  };

  const allowBtn = makeEl("button", "允许", {
    _onClick: () => { allowClicked += 1; }
  });

  const agentNode = makeEl("span", agentText || "");
  const bubbles = [];

  const mainEl = {
    isConnected: true,
    closest: () => null,
    querySelectorAll(sel) {
      if (sel.includes('data-message-role="assistant"')) return bubbles;
      if (sel.includes("button")) return showAllowBtn ? [allowBtn] : [];
      return [];
    }
  };

  const documentObj = {
    title: title || "Muse",
    readyState: "complete",
    hidden: false,
    visibilityState: "visible",
    documentElement: makeEl("html"),
    head: makeEl("head"),
    body: makeEl("body"),
    activeElement: composer,
    createElement: (tag) => makeEl(tag),
    createTextNode: (t) => ({ nodeType: 3, textContent: t }),
    getElementById: (id) => (id === "muse-panel-root" ? makeEl("div") : null),
    execCommand: (cmd, _ui, val) => {
      if (cmd === "insertText") {
        composer.value = String(val || "");
        composer.innerText = String(val || "");
      }
      return true;
    },
    querySelector(sel) {
      if (sel.includes("chat_send_message") || sel.includes('aria-label="Send"') || sel.includes('aria-label="发送"')) return sendBtn;
      if (sel.includes("main")) return mainEl;
      if (sel.includes("textarea") || sel.includes("contenteditable")) return composer;
      return null;
    },
    querySelectorAll(sel) {
      if (sel.includes("profile-name") && agentNode.innerText) return [agentNode];
      if (sel.includes("textarea") || sel.includes("contenteditable")) return [composer];
      if (sel.includes("main")) return [mainEl];
      if (sel.includes("data-message-role=\"assistant\"")) return bubbles;
      if (sel.includes("button") && (sel.includes("send") || sel.includes("Send") || sel.includes("submit"))) return [sendBtn];
      if (sel === "button" || sel.includes("button, [role")) {
        const out = [sendBtn];
        if (showAllowBtn) out.push(allowBtn);
        return out;
      }
      return [];
    },
    addEventListener() {},
    removeEventListener() {}
  };

  const store = new Map();
  const windowObj = {
    location: locationObj,
    document: documentObj,
    navigator: { userAgent: "Chrome/130", clipboard: {} },
    localStorage: {
      getItem: (k) => store.has(k) ? store.get(k) : null,
      setItem: (k, v) => store.set(k, String(v)),
      removeItem: (k) => store.delete(k)
    },
    innerWidth: 1280,
    innerHeight: 800,
    getComputedStyle: () => ({ display: "block", visibility: "visible", opacity: "1", pointerEvents: "auto" }),
    requestAnimationFrame: (fn) => fn(0),
    setTimeout: (fn, ms) => {
      fakeNow += Math.min(Number(ms || 0), 2000);
      Promise.resolve().then(() => { try { fn(); } catch (_) {} });
      return 1;
    },
    clearTimeout() {},
    setInterval: () => 1,
    clearInterval() {},
    addEventListener() {},
    removeEventListener() {},
    dispatchEvent() { return true; },
    postMessage() {},
    HTMLTextAreaElement: function() {},
    HTMLInputElement: function() {},
    Event: class Event { constructor(t) { this.type = t; } },
    KeyboardEvent: class KeyboardEvent { constructor(t) { this.type = t; } },
    MouseEvent: class MouseEvent { constructor(t) { this.type = t; } },
    InputEvent: class InputEvent { constructor(t) { this.type = t; } },
    URL,
    Date: Object.assign(function() { return new Date(fakeNow); }, Date, { now: () => fakeNow }),
    Promise,
    console: { log() {}, warn() {}, error() {}, debug() {} }
  };
  windowObj.window = windowObj;
  windowObj.self = windowObj;
  windowObj.top = windowObj;
  windowObj.globalThis = windowObj;
  windowObj.chrome = { runtime: { sendMessage: (_m, cb) => cb?.({ ok: true }), onMessage: { addListener() {} } } };

  const ctx = vm.createContext(windowObj);
  vm.runInContext(src, ctx, { filename: "muse-ui.js" });
  return {
    api: windowObj.__museAutomation,
    sentTexts,
    getAllowClicked: () => allowClicked,
    setTitle: (t) => { documentObj.title = t; },
    setAgentText: (t) => { agentNode.innerText = t; agentNode.textContent = t; }
  };
}

(async () => {
  // 1) readMuseAgentName filters generic titles and extracts real DOM name
  const h1 = makeHarness({ title: "New Thread - Muse", agentText: "", showAllowBtn: false, quotaAfterSend: false });
  assert.strictEqual(h1.api.readMuseAgentName(), "", "Generic title must return empty string");
  h1.setTitle("Muse");
  assert.strictEqual(h1.api.readMuseAgentName(), "");
  h1.setAgentText("Videostaff LD");
  assert.strictEqual(h1.api.readMuseAgentName(), "Videostaff LD");

  // 2) executeFastAsyncMuseTask: verbatim prompt + Allow click + nudge + clean thread_url + dispatched
  const h2 = makeHarness({ title: "Muse", agentText: "Muse-01", showAllowBtn: true, quotaAfterSend: false });
  const r2 = await h2.api.executeFastAsyncMuseTask({
    task_id: "ProjA::S01::R1",
    segment_name: "S01",
    dispatch_mode: "fast_async",
    assigned_muse_name: "Muse-01",
    fast_dispatch_prompt: "VERBATIM_FAST_PROMPT_123",
    observe_sec: 5,
    send_nudge: true,
    nudge_text: "NUDGE_MSG_456",
    images: []
  });
  assert.strictEqual(r2.status, "dispatched", "r2=" + JSON.stringify(r2));
  assert.strictEqual(r2.fast_async, true);
  assert.strictEqual(r2.clicked_allow, true);
  assert.strictEqual(h2.getAllowClicked(), 1);
  assert.strictEqual(r2.thread_url, "https://muse.ai/thread/fast-999");
  assert.strictEqual(h2.sentTexts[0], "VERBATIM_FAST_PROMPT_123");
  assert.strictEqual(h2.sentTexts[1], "NUDGE_MSG_456");

  // 3) Immediate QUOTA_EXHAUSTED abort during observation window
  const h3 = makeHarness({ title: "Muse", agentText: "Muse-02", showAllowBtn: false, quotaAfterSend: true });
  const r3 = await h3.api.executeFastAsyncMuseTask({
    task_id: "ProjA::S02::R1",
    segment_name: "S02",
    dispatch_mode: "fast_async",
    assigned_muse_name: "Muse-02",
    fast_dispatch_prompt: "VERBATIM_FAST_PROMPT_QUOTA",
    observe_sec: 5,
    send_nudge: true,
    nudge_text: "SHOULD_NOT_SEND_NUDGE",
    images: []
  });
  assert.strictEqual(r3.status, "failed");
  assert.strictEqual(r3.error_code, "QUOTA_EXHAUSTED");
  assert.strictEqual(r3.quota_exhausted, true);
  assert.strictEqual(h3.sentTexts.length, 1, "Must abort before nudge on quota exhausted");

  console.log("NODE_MUSE_UI_HARNESS_OK");
  process.exit(0);
})().catch((err) => {
  console.error(err);
  process.exit(1);
});
"""
    proc = subprocess.run(
        ["node", "-e", harness, str(js_path)],
        capture_output=True,
        text=True,
        encoding="utf-8",
        timeout=30,
    )
    assert proc.returncode == 0, f"Node harness failed:\nSTDOUT:\n{proc.stdout}\nSTDERR:\n{proc.stderr}"
    assert "NODE_MUSE_UI_HARNESS_OK" in proc.stdout


# ─────────────────────────────────────────────────────────────
# 4. Headless PyQt6 UI smoke tests
# ─────────────────────────────────────────────────────────────

def test_remember_muse_identity_dialog_and_launch_by_name():
    _ensure_qapp()
    from PyQt6.QtWidgets import QLineEdit
    from views.browser_manager_tab import BrowserManagerTabWidget, RememberMuseIdentityDialog

    with tempfile.TemporaryDirectory() as td:
        tmp = Path(td)
        bm = _make_bm_with_profiles(
            tmp,
            [
                {"id": "p1", "display_name": "P1", "profile_dir": "Profile 1", "enabled": True, "group": "Muse分组"},
                {"id": "p2", "display_name": "P2", "profile_dir": "Profile 2", "enabled": True, "group": "Muse分组"},
            ],
        )

        class _FakeServer:
            def get_online_clients(self, platform=None):
                items = [
                    {"client_id": "c1", "instance_id": "inst1", "platform": "muse", "url": "https://muse.ai/thread/1", "muse_detected_name": "Muse-One"},
                    {"client_id": "c2", "instance_id": "inst2", "platform": "muse", "url": "https://muse.ai/thread/2", "muse_detected_name": "Muse-Two"},
                ]
                if platform:
                    return [c for c in items if c.get("platform") == platform]
                return items

        dlg = RememberMuseIdentityDialog(bm, _FakeServer())
        try:
            assert len(dlg._row_cids) == 2
            # Force duplicate name across two checked rows -> must reject
            dlg._row_combos[0].setCurrentIndex(1)  # p1
            dlg._row_combos[1].setCurrentIndex(2)  # p2
            dlg._row_name_edits[0].setText("Dup-Muse")
            dlg._row_name_edits[1].setText("dup-muse")
            ok_dup, saved_dup, msg_dup = dlg.save_selected()
            assert ok_dup is False and saved_dup == 0 and "重复" in msg_dup

            # Assign unique names -> must succeed & persist
            dlg._row_name_edits[0].setText("Muse-One")
            dlg._row_name_edits[1].setText("Muse-Two")
            ok_save, saved_cnt, _msg = dlg.save_selected()
            assert ok_save is True and saved_cnt == 2
            assert bm.get_profile_by_muse_name("muse-one")["id"] == "p1"
            assert bm.get_profile_by_muse_name("MUSE-TWO")["id"] == "p2"
        finally:
            dlg.close()

        # Test launch_muse_by_name resolves profile & passes thread_url to launcher
        tab = BrowserManagerTabWidget(bm, _FakeServer())
        try:
            launched = []
            with mock.patch("views.browser_manager_tab.launch_browser_profile", side_effect=lambda prof, url, **kw: (launched.append((prof["id"], url)) or (True, "ok"))):
                with mock.patch.object(tab, "_ensure_plugin_server_started"):
                    ok_l, _m = tab.launch_muse_by_name("muse-one", target_url="https://muse.ai/thread/abc")
                    assert ok_l is True
                    assert launched == [("p1", "https://muse.ai/thread/abc")]
                    ok_miss, msg_miss = tab.launch_muse_by_name("no-such-muse")
                    assert ok_miss is False and "未在浏览器管理中找到" in msg_miss
        finally:
            tab.close()


def test_unified_settings_exclusive_muse_cloud_toggle():
    _ensure_qapp()
    from models.config_manager import ConfigManager
    from views.unified_settings_dialog import UnifiedSettingsDialog

    with tempfile.TemporaryDirectory() as td:
        cm = ConfigManager(td)
        orig_provider = getattr(cm, "muse_cloud_provider", "cloudflare_r2")
        orig_drive = getattr(cm, "muse_drive_output_url", "")
        dlg = UnifiedSettingsDialog(cm)
        try:
            dlg.rad_muse_cloud_r2.setChecked(True)
            assert dlg.edt_muse_r2_worker_url.isEnabled() is True
            assert dlg.edt_muse_r2_signing_key.isEnabled() is True
            assert dlg.edt_muse_drive_output_url.isEnabled() is False

            dlg.rad_muse_cloud_drive.setChecked(True)
            assert dlg.edt_muse_r2_worker_url.isEnabled() is False
            assert dlg.edt_muse_r2_signing_key.isEnabled() is False
            assert dlg.edt_muse_drive_output_url.isEnabled() is True
        finally:
            cm.muse_cloud_provider = orig_provider
            cm.muse_drive_output_url = orig_drive
            dlg.close()


def test_story_video_tab_three_mode_bars_and_rolling_single_task_lock():
    _ensure_qapp()
    from models.config_manager import ConfigManager
    from views.story_video_tab import StoryVideoTabWidget

    with tempfile.TemporaryDirectory() as td:
        from services.plugin_server import PluginServer
        cm = ConfigManager(td)
        ps = PluginServer()
        orig_mode = getattr(cm, "muse_exec_mode", "direct")
        tab = StoryVideoTabWidget(ps, cm)
        try:
            assert hasattr(tab, "frame_muse_mode_bar")
            assert hasattr(tab, "frame_muse_fast_bar")
            assert hasattr(tab, "frame_muse_sheet_bar")

            cm.muse_exec_mode = "direct"
            tab._apply_muse_exec_mode_ui()
            assert tab.frame_muse_fast_bar.isHidden() is True
            assert tab.frame_muse_sheet_bar.isHidden() is True

            cm.muse_exec_mode = "fast_async"
            tab._apply_muse_exec_mode_ui()
            assert tab.frame_muse_fast_bar.isHidden() is False
            assert tab.frame_muse_sheet_bar.isHidden() is True

            cm.muse_exec_mode = "sheet_patrol"
            tab._apply_muse_exec_mode_ui()
            assert tab.frame_muse_fast_bar.isHidden() is True
            assert tab.frame_muse_sheet_bar.isHidden() is False

            # Strict single-task-per-account rolling guard
            tab._muse_fast_dispatch_active = True
            assert tab._try_continue_muse_rolling_client("cid_1") is False

            tab._muse_fast_dispatch_active = False
            assert tab._try_continue_muse_rolling_client("cid_1", prev_task={"dispatch_mode": "fast_async"}) is False
        finally:
            cm.muse_exec_mode = orig_mode
            tab.close()


def _run_all():
    fns = [
        obj for name, obj in globals().items()
        if name.startswith("test_") and inspect.isfunction(obj)
    ]
    passed = 0
    for fn in fns:
        t0 = time.time()
        fn()
        print(f"PASS {fn.__name__} ({(time.time() - t0)*1000:.1f}ms)")
        passed += 1
    print(f"\nALL {passed}/{len(fns)} TESTS PASSED")


if __name__ == "__main__":
    _run_all()
