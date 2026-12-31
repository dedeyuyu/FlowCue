# -*- coding: utf-8 -*-
"""Comprehensive tests for GPT Image module (model, collage, plugin server, browser manager & UI)."""

import base64
import io
import json
import os
import sys
import tempfile
import zipfile
from pathlib import Path

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from PIL import Image
from PyQt6.QtWidgets import QApplication

from models.browser_manager_model import BrowserManagerModel, DEFAULT_GPT_URL
from models.config_manager import ConfigManager
from models.gpt_image_model import GptImageModel, sanitize_gpt_filename_stem, split_image_entries
from services.browser_launcher import BrowserProfileLeaseManager, BrowserWaveScheduler
from services.gpt_image_collage import (
    build_gpt_final_prompt,
    make_collage,
    prepare_gpt_upload_files,
)
from services.plugin_server import PluginServer
from views.browser_manager_tab import BrowserManagerTabWidget, RememberOnlinePagesDialog
from views.gpt_image_tab import GptImageTabWidget


def _png_bytes(color=(30, 120, 210), size=(64, 64)) -> bytes:
    buf = io.BytesIO()
    Image.new("RGB", size, color).save(buf, format="PNG")
    return buf.getvalue()


def _data_url_png(color=(200, 80, 40), size=(48, 48)) -> str:
    b64 = base64.b64encode(_png_bytes(color=color, size=size)).decode("ascii")
    return f"data:image/png;base64,{b64}"


def _write_minimal_xlsx(path: Path, rows: list[list[str]]):
    def _col_letter(idx: int) -> str:
        s = ""
        n = idx + 1
        while n > 0:
            n, r = divmod(n - 1, 26)
            s = chr(65 + r) + s
        return s

    row_xml = []
    for r_idx, row in enumerate(rows, start=1):
        cells = []
        for c_idx, val in enumerate(row):
            ref = f"{_col_letter(c_idx)}{r_idx}"
            esc = (
                str(val or "")
                .replace("&", "&amp;")
                .replace("<", "&lt;")
                .replace(">", "&gt;")
            )
            cells.append(f'<c r="{ref}" t="inlineStr"><is><t>{esc}</t></is></c>')
        row_xml.append(f'<row r="{r_idx}">{"".join(cells)}</row>')

    sheet_xml = (
        '<?xml version="1.0" encoding="UTF-8"?>'
        '<worksheet xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main">'
        f'<sheetData>{"".join(row_xml)}</sheetData></worksheet>'
    )
    wb_xml = (
        '<?xml version="1.0" encoding="UTF-8"?>'
        '<workbook xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main" '
        'xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/relationships">'
        '<sheets><sheet name="Sheet1" sheetId="1" r:id="rId1"/></sheets></workbook>'
    )
    rels_xml = (
        '<?xml version="1.0" encoding="UTF-8"?>'
        '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
        '<Relationship Id="rId1" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/worksheet" Target="worksheets/sheet1.xml"/>'
        '</Relationships>'
    )
    ct_xml = (
        '<?xml version="1.0" encoding="UTF-8"?>'
        '<Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types">'
        '<Default Extension="rels" ContentType="application/vnd.openxmlformats-package.relationships+xml"/>'
        '<Default Extension="xml" ContentType="application/xml"/>'
        '<Override PartName="/xl/workbook.xml" ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet.main+xml"/>'
        '<Override PartName="/xl/worksheets/sheet1.xml" ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.worksheet+xml"/>'
        '</Types>'
    )
    with zipfile.ZipFile(path, "w", zipfile.ZIP_DEFLATED) as zf:
        zf.writestr("[Content_Types].xml", ct_xml)
        zf.writestr("xl/workbook.xml", wb_xml)
        zf.writestr("xl/_rels/workbook.xml.rels", rels_xml)
        zf.writestr("xl/worksheets/sheet1.xml", sheet_xml)


def test_1_collage_and_prompt_builder():
    with tempfile.TemporaryDirectory() as tmp:
        d = Path(tmp)
        imgs = []
        for i in range(5):
            p = d / f"ref_{i + 1}.png"
            p.write_bytes(_png_bytes(color=(40 * i, 100, 220), size=(120, 160)))
            imgs.append(p)

        # <=3 images with auto_collage_over_3=True stays raw
        files_s, coll_s, legend_s = prepare_gpt_upload_files(imgs[:3], d / "out_small", "t1", auto_collage_over_3=True)
        assert coll_s is False
        assert len(files_s) == 3
        assert len(legend_s) == 3

        # >3 images with auto_collage_over_3=True produces collage + legend
        files_b, coll_b, legend_b = prepare_gpt_upload_files(imgs, d / "out_big", "t2", auto_collage_over_3=True)
        assert coll_b is True
        assert len(files_b) == 1
        assert Path(files_b[0]).is_file()

        # >3 images with auto_collage_over_3=False keeps raw when <=10
        files_n, coll_n, _ = prepare_gpt_upload_files(imgs, d / "out_no", "t3", auto_collage_over_3=False)
        assert coll_n is False
        assert len(files_n) == 5

        final_p = build_gpt_final_prompt(
            "教堂中虔诚祷告的西班牙老人",
            size="9:16",
            ref_legend=legend_b,
            used_collage=True,
        )
        assert "9:16" in final_p
        assert "教堂中虔诚祷告" in final_p
        assert "参考图对应关系" in final_p
        assert "图1" in final_p and "图5" in final_p
    print("PASS - Test 1: GPT collage (>3 images), file prep & size prompt builder")


def test_2_model_table_import_multi_image_save_and_daily_anomaly():
    with tempfile.TemporaryDirectory() as tmp:
        d = Path(tmp)
        data_dir = d / "data"
        out_dir = d / "gpt_outputs"
        m = GptImageModel(data_dir)
        m.set_output_dir(out_dir)

        assert sanitize_gpt_filename_stem('a/b:c*?"<>|') == "a_b_c______"
        assert len(split_image_entries("https://x.com/a.png, https://x.com/b.png\nC:\\c.png; d.png|e.png")) == 5

        # Headered CSV/TSV & headerless order [任务名称, 描述词, 图片链接, 尺寸]
        parsed = m.parse_delimited_text("封面_01\t女孩微笑\timg1.png;img2.png\t9:16\n海报_02\t纯文字生图\t\t")
        assert len(parsed) == 2
        assert parsed[0]["name"] == "封面_01"
        assert parsed[0]["size"] == "9:16"
        assert len(parsed[0]["images"]) == 2
        assert parsed[1]["images"] == []

        # Real .xlsx import (no openpyxl required)
        xlsx_p = d / "tasks.xlsx"
        _write_minimal_xlsx(xlsx_p, [
            ["任务名称", "描述词", "图片链接", "尺寸"],
            ["镜头A", "金色日落街道", str(d / "ref1.png"), "16:9"],
            ["镜头B", "月光庭院", "", ""],
        ])
        xlsx_items = GptImageModel.import_from_table_file(xlsx_p)
        assert len(xlsx_items) == 2
        assert xlsx_items[0]["name"] == "镜头A"
        assert xlsx_items[0]["size"] == "16:9"
        assert xlsx_items[1]["name"] == "镜头B"

        added = m.add_tasks(xlsx_items)
        assert len(added) == 2
        t0 = added[0]

        # Multi-image save (1 task -> 2 output images preserved without overwrite)
        saved = m.save_generated_images(t0["id"], [_data_url_png((255, 0, 0)), _data_url_png((0, 255, 0))])
        assert len(saved) == 2
        assert Path(saved[0]).name == "镜头A.png" and Path(saved[0]).is_file()
        assert Path(saved[1]).name == "镜头A_2.png" and Path(saved[1]).is_file()
        assert m.get_task(t0["id"])["status"] == "success"

        # Daily anomaly marking & persistence
        m.mark_account_anomaly("FC-GPT1", "quota_exceeded", "配额已用尽", email="gpt1@example.com")
        m2 = GptImageModel(data_dir)
        assert m2.get_today_anomaly("FC-GPT1") is not None
        assert len(m2.list_today_anomalies()) == 1
        # Simulate yesterday entry gets pruned
        m2.daily_anomalies["old_acc"] = {"date": "2020-01-01", "reason": "quota"}
        m2.save()
        m3 = GptImageModel(data_dir)
        assert "old_acc" not in m3.daily_anomalies
        assert m3.clear_today_anomalies() == 1
    print("PASS - Test 2: GptImageModel .xlsx/.tsv import, 2-image save & daily anomaly lifecycle")


def test_3_browser_manager_plugin_server_and_gpt_tab(app: QApplication):
    with tempfile.TemporaryDirectory() as tmp:
        d = Path(tmp)
        cm = ConfigManager(d / "cfg")
        bm = BrowserManagerModel(d / "bm")
        p1 = bm.add_profile({
            "exe_path": r"C:\Fake\chrome.exe",
            "user_data_dir": r"C:\Fake\UD",
            "profile_dir": "Default",
            "remark": "GPT号1",
            "instance_id": "FC-G001",
            "email": "g1@example.com",
        })
        p2 = bm.add_profile({
            "exe_path": r"C:\Fake\chrome.exe",
            "user_data_dir": r"C:\Fake\UD",
            "profile_dir": "Profile 1",
            "remark": "GPT号2",
            "instance_id": "FC-G002",
            "email": "g2@example.com",
        })
        assert bm.get_effective_url(p1, "chatgpt") == DEFAULT_GPT_URL
        _, field = bm.remember_url_for_profile(p1["id"], "https://chatgpt.com/c/abc-123", "auto")
        assert field == "gpt_url"
        assert bm.get_effective_url(bm.get_profile(p1["id"]), "chatgpt") == "https://chatgpt.com/c/abc-123"

        # PluginServer origin & platform separation
        ps = PluginServer(port=0)
        assert ps._is_allowed_origin("https://chatgpt.com") is True
        assert ps._platform_group({"platform": "chatgpt"}) == "chatgpt"
        assert ps._group_base_client_id("FC-G001", "chatgpt") == "FC-G001@gpt"

        class _Sock:
            def __init__(self):
                self.sent = []
            def sendTextMessage(self, s):
                self.sent.append(json.loads(s))
            def peerAddress(self):
                class _A:
                    def toString(self): return "127.0.0.1"
                return _A()

        s_gpt1, s_gpt2, s_flow = _Sock(), _Sock(), _Sock()
        ps.clients = {
            s_flow: {"client_id": "FC-G001", "instance_id": "FC-G001", "platform": "flow", "url": "https://flow.google.com/", "status": "idle"},
            s_gpt1: {"client_id": "FC-G001@gpt", "instance_id": "FC-G001", "platform": "chatgpt", "url": "https://chatgpt.com/", "email": "g1@example.com", "status": "idle"},
            s_gpt2: {"client_id": "FC-G002@gpt", "instance_id": "FC-G002", "platform": "chatgpt", "url": "https://chatgpt.com/", "email": "g2@example.com", "status": "idle"},
        }
        assert len(ps.get_online_clients("chatgpt")) == 2
        assert len(ps.get_online_clients("flow")) == 1

        # BrowserWaveScheduler chatgpt client filter
        sched = BrowserWaveScheduler(bm, ps)
        sched.platform = "chatgpt"
        wave_c = sched._online_platform_clients()
        assert len(wave_c) == 2

        # BrowserManagerTabWidget displays 9-col layout (incl. 3-platform quota pills) & RememberOnlinePagesDialog recognizes GPT
        bm_tab = BrowserManagerTabWidget(bm, ps)
        try:
            assert bm_tab.tbl_profiles.columnCount() == 9
            r0 = bm_tab._visible_profile_ids.index(p1["id"])
            assert "GPT" in bm_tab.tbl_profiles.item(r0, bm_tab.COL_STATUS).text()
            dlg = RememberOnlinePagesDialog(bm, ps)
            assert dlg.tbl_online.rowCount() >= 2
            dlg.close()
        finally:
            bm_tab.cleanup()
            bm_tab.close()

        # GptImageTabWidget: <=1100px width, max_tasks_per_account cap, daily anomaly + deferred retry
        gpt_tab = GptImageTabWidget(ps, cm)
        try:
            assert gpt_tab.minimumSizeHint().width() <= 1100, f"Width too large: {gpt_tab.minimumSizeHint().width()}"
            gpt_tab.model.set_output_dir(d / "gpt_out")
            gpt_tab._load_settings_to_ui()
            gpt_tab.model.add_tasks([
                {"name": "T1", "prompt": "cat 1", "size": "1:1"},
                {"name": "T2", "prompt": "cat 2", "size": "9:16"},
                {"name": "T3", "prompt": "cat 3", "size": "16:9"},
                {"name": "T4", "prompt": "cat 4", "size": ""},
                {"name": "T5", "prompt": "cat 5", "size": ""},
            ])
            gpt_tab.spin_max_per_acc.setValue(2)  # 2 accounts * 2 = max 4 tasks per round
            gpt_tab.refresh_table()

            # Simulate anomaly on FC-G002 before starting + batch_concurrency=2 -> only 1 task sent to FC-G001 in Batch 1
            s_gpt1.sent.clear()
            s_gpt2.sent.clear()
            gpt_tab.model.update_settings(stagger_sec=0.0, task_timeout_sec=300)
            gpt_tab.spin_batch_concurrency.setValue(2)
            gpt_tab.model.mark_account_anomaly("FC-G002", "quota_exceeded", "quota full")
            dispatched = gpt_tab.on_start_run(silent=True)
            assert dispatched == 1, f"Expected 1 (1 healthy browser in Batch 1), got {dispatched}"
            if gpt_tab._prep_worker:
                gpt_tab._prep_worker.wait(5000)
                app.processEvents()
                app.processEvents()

            gpt_msgs_1 = [m for m in s_gpt1.sent if m.get("type") == "execute_gpt_tasks"]
            gpt_msgs_2 = [m for m in s_gpt2.sent if m.get("type") == "execute_gpt_tasks"]
            assert len(gpt_msgs_1) == 1
            assert len(gpt_msgs_2) == 0
            assert len(gpt_msgs_1[0]["tasks"]) == 1
            assert gpt_msgs_1[0]["settings"]["timeout_ms"] == 300000
            bid = gpt_msgs_1[0]["batch_id"]
            t1_id = gpt_msgs_1[0]["tasks"][0]["task_id"]

            # T1 completes with 2 images, then FC-G001 triggers anomaly so Batch 2 does NOT fire
            gpt_tab._on_hosted_event({
                "client_id": "FC-G001@gpt",
                "type": "gpt_task_result",
                "message": {
                    "batch_id": bid,
                    "task_id": t1_id,
                    "images": [
                        {"data_url": _data_url_png((10, 20, 30)), "ext": "png"},
                        {"data_url": _data_url_png((30, 40, 50)), "ext": "png"},
                    ],
                },
            })
            gpt_tab._on_hosted_event({
                "client_id": "FC-G001@gpt",
                "type": "gpt_account_anomaly",
                "message": {"batch_id": bid, "instance_id": "FC-G001", "reason": "quota_exceeded", "message": "今日上限"},
            })
            gpt_tab._on_hosted_event({
                "client_id": "FC-G001@gpt",
                "type": "gpt_batch_finished",
                "message": {"batch_id": bid, "done_count": 1, "fail_count": 0, "halted_by_anomaly": True},
            })

            assert gpt_tab.model.get_task(t1_id)["status"] == "success"
            assert len(gpt_tab.model.get_task(t1_id)["saved_files"]) == 2
            assert gpt_tab.model.get_today_anomaly("FC-G001") is not None
            assert gpt_tab._is_running is False
        finally:
            gpt_tab.cleanup()
            gpt_tab.close()
            ps.stop()

    print("PASS - Test 3: BrowserManager, PluginServer, WaveScheduler & GptImageTabWidget E2E")


def test_4_batched_parallel_dispatch_and_disconnect_cleanup(app: QApplication):
    """Verify batch_concurrency=2 executes 6 tasks across 4 browsers in strict sequential batches of 2."""
    with tempfile.TemporaryDirectory() as tmp:
        d = Path(tmp)
        cm = ConfigManager(d / "cfg")
        ps = PluginServer(port=0)

        class _Sock:
            def __init__(self):
                self.sent = []
            def sendTextMessage(self, s):
                self.sent.append(json.loads(s))

        socks = [_Sock(), _Sock(), _Sock(), _Sock()]
        cids = ["FC-B1@gpt", "FC-B2@gpt", "FC-B3@gpt", "FC-B4@gpt"]
        ps.clients = {
            s: {"client_id": cid, "instance_id": cid.split("@")[0], "platform": "chatgpt", "url": "https://chatgpt.com/", "status": "idle"}
            for s, cid in zip(socks, cids)
        }
        sock_by_cid = dict(zip(cids, socks))

        tab = GptImageTabWidget(ps, cm)
        try:
            assert tab.minimumSizeHint().width() <= 1100
            tab.model.set_output_dir(d / "out")
            tab.model.update_settings(stagger_sec=0.0)
            tab._load_settings_to_ui()
            tab.spin_batch_concurrency.setValue(2)
            tab.spin_max_per_acc.setValue(2)
            tab.model.add_tasks([{"name": f"Job_{i+1}", "prompt": f"scene {i+1}"} for i in range(6)])
            tab.refresh_table()

            # Batch 1: ONLY 2 browsers (B1, B2) receive 1 task each
            cnt1 = tab.on_start_run(silent=True)
            assert cnt1 == 2
            tab._prep_worker.wait(5000)
            app.processEvents()
            app.processEvents()

            assert len(tab._active_batches) == 2
            batch1_items = list(tab._active_batches.items())
            assert [info["client_id"] for _b, info in batch1_items] == ["FC-B1@gpt", "FC-B2@gpt"]
            assert len(sock_by_cid["FC-B3@gpt"].sent) == 0
            assert len(sock_by_cid["FC-B4@gpt"].sent) == 0

            # Finish ONLY B1 first -> Batch 2 must NOT start yet while B2 is still running
            bid1, info1 = batch1_items[0]
            tab._on_hosted_event({
                "client_id": info1["client_id"],
                "type": "gpt_task_result",
                "message": {"batch_id": bid1, "task_id": info1["task_ids"][0], "images": [{"data_url": _data_url_png()}]},
            })
            tab._on_hosted_event({
                "client_id": info1["client_id"],
                "type": "gpt_batch_finished",
                "message": {"batch_id": bid1, "done_count": 1, "fail_count": 0},
            })
            assert len(tab._active_batches) == 1
            assert len(sock_by_cid["FC-B3@gpt"].sent) == 0

            # Finish B2 -> Batch 2 MUST start automatically on B3 & B4
            bid2, info2 = batch1_items[1]
            tab._on_hosted_event({
                "client_id": info2["client_id"],
                "type": "gpt_task_result",
                "message": {"batch_id": bid2, "task_id": info2["task_ids"][0], "images": [{"data_url": _data_url_png()}]},
            })
            tab._on_hosted_event({
                "client_id": info2["client_id"],
                "type": "gpt_batch_finished",
                "message": {"batch_id": bid2, "done_count": 1, "fail_count": 0},
            })
            tab._prep_worker.wait(5000)
            app.processEvents()
            app.processEvents()

            assert tab._run_batch_idx == 2
            batch2_items = list(tab._active_batches.items())
            assert [info["client_id"] for _b, info in batch2_items] == ["FC-B3@gpt", "FC-B4@gpt"]

            # Complete B3, disconnect B4 mid-batch -> B4 task marked failed & Batch 3 still launches cleanly
            bid3, info3 = batch2_items[0]
            tab._on_hosted_event({
                "client_id": info3["client_id"],
                "type": "gpt_task_result",
                "message": {"batch_id": bid3, "task_id": info3["task_ids"][0], "images": [{"data_url": _data_url_png()}]},
            })
            tab._on_hosted_event({
                "client_id": info3["client_id"],
                "type": "gpt_batch_finished",
                "message": {"batch_id": bid3, "done_count": 1, "fail_count": 0},
            })
            bid4, info4 = batch2_items[1]
            b4_tid = info4["task_ids"][0]
            tab._on_client_disconnected("FC-B4@gpt")
            assert tab.model.get_task(b4_tid)["status"] == "failed"  # deferred retry!
            tab._prep_worker.wait(5000)
            app.processEvents()
            app.processEvents()

            assert tab._run_batch_idx == 3
            assert len(tab._active_batches) == 2

            # Complete Batch 3 -> run finishes automatically
            for bid_x, info_x in list(tab._active_batches.items()):
                tab._on_hosted_event({
                    "client_id": info_x["client_id"],
                    "type": "gpt_task_result",
                    "message": {"batch_id": bid_x, "task_id": info_x["task_ids"][0], "images": [{"data_url": _data_url_png()}]},
                })
                tab._on_hosted_event({
                    "client_id": info_x["client_id"],
                    "type": "gpt_batch_finished",
                    "message": {"batch_id": bid_x, "done_count": 1, "fail_count": 0},
                })

            assert tab._is_running is False
            assert sum(1 for t in tab.model.tasks if t["status"] == "success") == 5
            assert sum(1 for t in tab.model.tasks if t["status"] == "failed") == 1
            assert tab.model.reset_failed_tasks_to_pending() == 1
        finally:
            tab.cleanup()
            tab.close()
            ps.stop()

    print("PASS - Test 4: Batched parallel dispatch (2-per-batch across 4 accounts), disconnect & deferred retry")


def test_5_project_two_stage_review_and_rework(app):
    """验收项 1~6：总根目录双阶段自动落盘、左大任务+右阶段Tab联动、全局并发、审片备注、无损二次返修归档与空槽重出图。"""
    import tempfile
    from PyQt6.QtGui import QGuiApplication
    from PyQt6.QtWidgets import QMessageBox
    from models.config_manager import ConfigManager
    from models.gpt_image_model import GPT_STAGE_ASSETS, GPT_STAGE_KEYFRAMES
    from services.plugin_server import PluginServer
    from views.gpt_image_tab import GptImageTabWidget
    from views.gpt_image_review_dialog import GptImageReviewDialog, _ImageLightboxDialog

    with tempfile.TemporaryDirectory() as tmp:
        d = Path(tmp)
        cm = ConfigManager(d)
        ps = PluginServer(port=0)

        class _Sock:
            def __init__(self):
                self.sent = []
            def sendTextMessage(self, s):
                self.sent.append(json.loads(s))

        socks = [_Sock(), _Sock()]
        cids = ["FC-P1@gpt", "FC-P2@gpt"]
        ps.clients = {
            s: {"client_id": cid, "instance_id": cid.split("@")[0], "platform": "chatgpt", "url": "https://chatgpt.com/", "status": "idle"}
            for s, cid in zip(socks, cids)
        }
        sock_by_cid = dict(zip(cids, socks))

        tab = GptImageTabWidget(ps, cm)
        orig_msg_info = QMessageBox.information
        try:
            QMessageBox.information = staticmethod(lambda *args, **kwargs: QMessageBox.StandardButton.Ok)
            assert tab.minimumSizeHint().width() <= 1100
            story_root = d / "story_projects"
            tab.model.set_projects_root_dir(story_root)
            tab.model.update_settings(stagger_sec=0.0)
            tab._load_settings_to_ui()
            tab.spin_batch_concurrency.setValue(2)
            tab.spin_max_per_acc.setValue(5)

            p1 = "T000027-最后面包"
            p2 = "T000028-银币奇迹"
            added = tab.model.add_tasks([
                {"project_name": p1, "stage": GPT_STAGE_ASSETS, "name": "A1_天使", "prompt": "p1 asset", "size": "16:9"},
                {"project_name": p1, "stage": GPT_STAGE_KEYFRAMES, "name": "K1_面包店", "prompt": "p1 kf", "size": "9:16"},
                {"project_name": p2, "stage": GPT_STAGE_ASSETS, "name": "A1_老人", "prompt": "p2 asset", "size": "16:9"},
                {"project_name": p2, "stage": GPT_STAGE_KEYFRAMES, "name": "K1_广场", "prompt": "p2 kf", "size": "9:16"},
            ])
            assert len(added) == 4
            tab.refresh_all()

            # 1) 左侧大任务 + 右侧双阶段联动过滤
            assert tab.list_projects.count() == 2
            tab._current_project_name = p1
            tab.stage_tab_bar.setCurrentIndex(0)  # assets
            tab.refresh_table()
            assert [tab.model.get_task(tid)["name"] for tid in tab._visible_task_ids] == ["A1_天使"]
            tab.stage_tab_bar.setCurrentIndex(1)  # keyframes
            tab.refresh_table()
            assert [tab.model.get_task(tid)["name"] for tid in tab._visible_task_ids] == ["K1_面包店"]

            # 2) 全局全部范围并行生图（2个并发，第1批2个 + 第2批2个）并各归其所在大任务阶段子目录
            gidx = tab.combo_run_scope.findData("global_all")
            tab.combo_run_scope.setCurrentIndex(gidx)
            assert tab.on_start_run(silent=True) == 2
            tab._prep_worker.wait(5000)
            app.processEvents()
            app.processEvents()

            # 验证派发载荷中的 output_dir 已分别路由至 P1 的正确目录
            sent0 = sock_by_cid["FC-P1@gpt"].sent[-1]["tasks"][0]
            sent1 = sock_by_cid["FC-P2@gpt"].sent[-1]["tasks"][0]
            assert Path(sent0["output_dir"]).resolve() == (story_root / p1 / "02_资产库_Batch1").resolve()
            assert Path(sent1["output_dir"]).resolve() == (story_root / p1 / "03_剧情关键帧_Batch2").resolve()

            for bid_x, info_x in list(tab._active_batches.items()):
                tab._on_hosted_event({
                    "client_id": info_x["client_id"],
                    "type": "gpt_task_result",
                    "message": {"batch_id": bid_x, "task_id": info_x["task_ids"][0], "images": [{"data_url": _data_url_png()}]},
                })
                tab._on_hosted_event({
                    "client_id": info_x["client_id"],
                    "type": "gpt_batch_finished",
                    "message": {"batch_id": bid_x, "done_count": 1, "fail_count": 0},
                })
            tab._prep_worker.wait(5000)
            app.processEvents()
            app.processEvents()

            # Batch 2 for P2
            sent_p2_a = sock_by_cid["FC-P1@gpt"].sent[-1]["tasks"][0]
            sent_p2_k = sock_by_cid["FC-P2@gpt"].sent[-1]["tasks"][0]
            assert Path(sent_p2_a["output_dir"]).resolve() == (story_root / p2 / "02_资产库_Batch1").resolve()
            assert Path(sent_p2_k["output_dir"]).resolve() == (story_root / p2 / "03_剧情关键帧_Batch2").resolve()
            for bid_x, info_x in list(tab._active_batches.items()):
                tab._on_hosted_event({
                    "client_id": info_x["client_id"],
                    "type": "gpt_task_result",
                    "message": {"batch_id": bid_x, "task_id": info_x["task_ids"][0], "images": [{"data_url": _data_url_png()}]},
                })
                tab._on_hosted_event({
                    "client_id": info_x["client_id"],
                    "type": "gpt_batch_finished",
                    "message": {"batch_id": bid_x, "done_count": 1, "fail_count": 0},
                })
            assert not tab._is_running
            assert (story_root / p1 / "02_资产库_Batch1" / "A1_天使.png").is_file()
            assert (story_root / p1 / "03_剧情关键帧_Batch2" / "01.png").is_file()
            assert (story_root / p2 / "02_资产库_Batch1" / "A1_老人.png").is_file()
            assert (story_root / p2 / "03_剧情关键帧_Batch2" / "01.png").is_file()

            # 3) 审片工作台与大图 Lightbox 标注「🔧 需返修」并持久化 gpt_review_notes.json + 复制汇总清单
            rev_dlg = GptImageReviewDialog(tab.model, initial_project=p1, initial_stage=GPT_STAGE_ASSETS, parent=tab)
            assert rev_dlg._cur_entries
            lb = _ImageLightboxDialog(rev_dlg._cur_entries, 0, tab.model, parent=rev_dlg)
            lb.txt_note.setPlainText("眼睛大小不一致，需要重写微调")
            lb._set_review_status("rework")
            lb.close()
            notes_json = story_root / p1 / "gpt_review_notes.json"
            assert notes_json.is_file()
            rev_dlg.on_copy_all_brief()
            cb_txt = QGuiApplication.clipboard().text()
            assert "eyes" in cb_txt or "眼睛大小不一致" in cb_txt
            rev_dlg.close()

            # 4) 二次返修无损归档至「返修/」（防重名自动加时间戳，绝不覆盖首次返修图）
            a1_tid = added[0]["id"]
            rw1 = tab.model.rework_task(a1_tid, prompt="p1 asset v2")
            assert rw1["task"]["status"] == "pending"
            assert len(rw1["archived_files"]) == 1
            assert not (story_root / p1 / "02_资产库_Batch1" / "A1_天使.png").exists()

            # 模拟二次生成后再返修一次 -> 返修/ 文件夹内应有 2 张独立命名文件，均未被覆盖
            tab.model.save_generated_images(a1_tid, [_data_url_png()])
            assert (story_root / p1 / "02_资产库_Batch1" / "A1_天使.png").is_file()
            rw2 = tab.model.rework_task(a1_tid, prompt="p1 asset v3")
            assert rw2["task"]["status"] == "pending"
            archived_all = list((story_root / p1 / "02_资产库_Batch1" / "返修").glob("A1_天使*.png"))
            assert len(archived_all) == 2

            # 5) 磁盘删图后空槽探测 sync_disk_slots
            p2_img = story_root / p2 / "02_资产库_Batch1" / "A1_老人.png"
            p2_img.unlink()
            assert tab.model.sync_disk_slots() >= 1
            assert tab.model.get_task(added[2]["id"])["status"] == "pending"
        finally:
            QMessageBox.information = orig_msg_info
            tab.cleanup()
            tab.close()
            ps.stop()

    print("PASS - Test 5: v1.5.0 fixed root routing, 2-project x 2-stage UI, global batch dispatch, review workbench & non-destructive double rework")


def test_6_five_subdirs_root_switch_and_disk_stage_view(app: QApplication):
    """v1.5.1：5 标准子目录、切换总根目录仅展示当前根目录大任务、无队列任务时仍展示阶段磁盘实图、下拉无截断。"""
    import tempfile
    from PIL import Image
    import time
    from PyQt6.QtCore import Qt
    from models.config_manager import ConfigManager
    from models.gpt_image_model import GPT_PROJECT_SUBDIRS
    from services.plugin_server import PluginServer
    from views.gpt_image_tab import GptImageTabWidget

    with tempfile.TemporaryDirectory() as tmp:
        d = Path(tmp)
        cm = ConfigManager(d / "cfg")
        ps = PluginServer(port=0)
        tab = GptImageTabWidget(ps, cm)
        try:
            # 1) 验证下拉防截断配置
            assert tab.combo_run_scope.view().minimumWidth() >= 170
            assert tab.combo_run_scope.view().textElideMode() == Qt.TextElideMode.ElideNone
            assert tab.minimumSizeHint().width() <= 1100

            # 2) 创建大任务必须生成全部 5 个标准子目录
            root_a = d / "RootA"
            tab.model.set_projects_root_dir(root_a)
            info_a = tab.model.create_project("老任务A")
            for sub in GPT_PROJECT_SUBDIRS:
                assert (root_a / "老任务A" / sub).is_dir(), f"Missing {sub}"
            assert len(info_a["subdirs"]) == 5

            # 3) 切换至全新总根目录 RootB（内置 任务1、任务2 及各自 02_资产库_Batch1 / 03_剧情关键帧_Batch2 图片）
            root_b = d / "RootB"
            for tn in ("任务1", "任务2"):
                for sub in GPT_PROJECT_SUBDIRS:
                    (root_b / tn / sub).mkdir(parents=True, exist_ok=True)
            Image.new("RGB", (64, 64), (0, 255, 0)).save(root_b / "任务1" / "02_资产库_Batch1" / "hero_asset.png")
            Image.new("RGB", (64, 96), (255, 128, 0)).save(root_b / "任务1" / "03_剧情关键帧_Batch2" / "kf_scene1.png")
            Image.new("RGB", (64, 64), (0, 0, 255)).save(root_b / "任务2" / "02_资产库_Batch1" / "prop_bag.png")

            tab.edt_projects_root.setText(str(root_b))
            tab._on_projects_root_edited()
            app.processEvents()

            proj_names = [tab.list_projects.item(i).data(Qt.ItemDataRole.UserRole) for i in range(tab.list_projects.count())]
            assert proj_names == ["任务1", "任务2"], proj_names

            # 选中 任务1 + 资产阶段 -> 显示 02_资产库_Batch1 中的 hero_asset.png
            tab._current_project_name = "任务1"
            tab.stage_tab_bar.setCurrentIndex(0)
            tab.refresh_table()
            assert tab.tbl_tasks.rowCount() == 1
            assert tab.tbl_tasks.item(0, 3).text() == "hero_asset"
            assert "1图" in tab.stage_tab_bar.tabText(0)

            # 切换至 剧情关键帧 -> 显示 03_剧情关键帧_Batch2 中的 kf_scene1.png
            tab.stage_tab_bar.setCurrentIndex(1)
            tab.refresh_table()
            assert tab.tbl_tasks.rowCount() == 1
            assert tab.tbl_tasks.item(0, 3).text() == "kf_scene1"
            assert "1图" in tab.stage_tab_bar.tabText(1)

            # v1.5.2: 验证右表支持 ExtendedSelection 且 delete_tasks(mode="project"/"stage") 彻底删除对应大任务/阶段任务
            from PyQt6.QtWidgets import QAbstractItemView
            from models.gpt_image_model import DEFAULT_PROJECT_NAME, GPT_STAGE_ASSETS, GPT_STAGE_KEYFRAMES
            assert tab.tbl_tasks.selectionMode() == QAbstractItemView.SelectionMode.ExtendedSelection
            tab.model.add_tasks([
                {"name": "legacy_1", "prompt": "p1", "project_name": DEFAULT_PROJECT_NAME, "stage": GPT_STAGE_ASSETS, "status": "success"},
                {"name": "legacy_2", "prompt": "p2", "project_name": DEFAULT_PROJECT_NAME, "stage": GPT_STAGE_KEYFRAMES, "status": "pending"},
                {"name": "t2_asset", "prompt": "p3", "project_name": "任务2", "stage": GPT_STAGE_ASSETS},
                {"name": "t2_kf", "prompt": "p4", "project_name": "任务2", "stage": GPT_STAGE_KEYFRAMES},
            ])
            assert DEFAULT_PROJECT_NAME in tab.model.discover_project_names()
            removed_proj = tab.model.delete_tasks(mode="project", project_name=DEFAULT_PROJECT_NAME)
            assert removed_proj == 2, removed_proj
            assert DEFAULT_PROJECT_NAME not in tab.model.discover_project_names()
            removed_stage = tab.model.delete_tasks(mode="stage", project_name="任务2", stage=GPT_STAGE_ASSETS)
            assert removed_stage == 1, removed_stage
            rem_t2 = [t for t in tab.model.tasks if t.get("project_name") == "任务2"]
            assert len(rem_t2) == 1 and rem_t2[0]["name"] == "t2_kf", rem_t2
        finally:
            tab.cleanup()
            tab.close()
            ps.stop()

    print("PASS - Test 6: v1.5.1 5 standard subdirs, clean root switching, stage disk images view & unclipped dropdowns")


def test_7_v161_status_dots_zoom_cooldown_and_smart_wave(app: QApplication):
    """v1.6.1：左栏红黄绿点、看图Ctrl+滚轮缩放、失败18h冷却、分批数量持久化与按任务数动态封顶。"""
    import time
    from PyQt6.QtCore import QEvent, QPoint, QPointF, Qt
    from PyQt6.QtGui import QWheelEvent
    from models.gpt_image_model import ACCOUNT_COOLDOWN_HOURS, GPT_STAGE_ASSETS, GPT_STAGE_KEYFRAMES
    from views.browser_manager_tab import WaveRunConfigDialog
    from views.gpt_image_review_dialog import GptImageReviewDialog, _GptReviewCard, _ImageLightboxDialog
    from views.story_video_tab import StoryDualWaveConfigDialog

    with tempfile.TemporaryDirectory() as tmp:
        d = Path(tmp)
        cm = ConfigManager(d / "cfg")
        ps = PluginServer(port=0)

        class _Sock:
            def __init__(self):
                self.sent = []
            def sendTextMessage(self, s):
                self.sent.append(json.loads(s))

        # 1) 状态点：全完成(绿) / 部分完成(黄, 含失败或未完成) / 全未完成(白)
        tab = GptImageTabWidget(ps, cm)
        try:
            root_dir = d / "gpt_root"
            tab.model.set_projects_root_dir(root_dir)
            t_done = tab.model.add_tasks([
                {"project_name": "P_Green", "stage": GPT_STAGE_ASSETS, "name": "G1", "prompt": "g1"},
                {"project_name": "P_Green", "stage": GPT_STAGE_KEYFRAMES, "name": "G2", "prompt": "g2"},
            ])
            for t in t_done:
                tab.model.save_generated_images(t["id"], [_data_url_png()])

            t_part = tab.model.add_tasks([
                {"project_name": "P_Yellow", "stage": GPT_STAGE_ASSETS, "name": "Y1", "prompt": "y1"},
                {"project_name": "P_Yellow", "stage": GPT_STAGE_ASSETS, "name": "Y2", "prompt": "y2", "status": "failed"},
            ])
            tab.model.save_generated_images(t_part[0]["id"], [_data_url_png()])

            tab.model.add_tasks([
                {"project_name": "P_White", "stage": GPT_STAGE_ASSETS, "name": "W1", "prompt": "w1"},
                {"project_name": "P_White", "stage": GPT_STAGE_ASSETS, "name": "W2", "prompt": "w2", "status": "failed"},
            ])
            tab.refresh_all()

            states = {}
            for i in range(tab.list_projects.count()):
                it = tab.list_projects.item(i)
                pname = it.data(Qt.ItemDataRole.UserRole)
                states[pname] = it.data(Qt.ItemDataRole.UserRole + 1)
                assert not it.icon().isNull(), f"Missing dot icon for {pname}"
            assert states["P_Green"] == "completed", states
            assert states["P_Yellow"] == "partial", states
            assert states["P_White"] == "empty", states

            # 2) 「看图与返修」画廊 Ctrl+滚轮缩放卡片与列数重排 + 高清灯箱 Ctrl+滚轮缩放
            rev = GptImageReviewDialog(tab.model, initial_project="P_Green", initial_stage=GPT_STAGE_ASSETS, parent=tab)
            rev.resize(1100, 720)
            rev.show()
            app.processEvents()
            w_init = rev._card_width
            ev_zoom_in = QWheelEvent(
                QPointF(100, 100), QPointF(100, 100),
                QPoint(0, 0), QPoint(0, 240),
                Qt.MouseButton.NoButton, Qt.KeyboardModifier.ControlModifier,
                Qt.ScrollPhase.NoScrollPhase, False,
            )
            QApplication.sendEvent(rev.scroll.viewport(), ev_zoom_in)
            app.processEvents()
            assert rev._card_width > w_init
            assert rev.slider_zoom.value() == rev._card_width
            cards = rev.gal_container.findChildren(_GptReviewCard)
            assert cards and cards[0].width() == rev._card_width
            rev._persist_card_width()
            assert tab.model.settings["review_card_width"] == rev._card_width

            lb = _ImageLightboxDialog(rev._cur_entries, 0, tab.model, parent=rev)
            lb.show()
            app.processEvents()
            assert lb._zoom == 0.0
            QApplication.sendEvent(lb.scroll.viewport(), ev_zoom_in)
            app.processEvents()
            assert lb._zoom > 1.0
            lb.close()
            rev.close()

            # 3) 明确额度耗尽失败立即触发 18 小时冷却并持久化，17.5h 仍在冷却，18.1h 自动解除
            s1, s2 = _Sock(), _Sock()
            ps.clients = {
                s1: {"client_id": "FC-FAIL1@gpt", "instance_id": "FC-FAIL1", "email": "f1@example.com", "platform": "chatgpt", "url": "https://chatgpt.com/", "status": "idle"},
                s2: {"client_id": "FC-OK1@gpt", "instance_id": "FC-OK1", "email": "ok1@example.com", "platform": "chatgpt", "url": "https://chatgpt.com/", "status": "idle"},
            }
            tab._is_running = True
            tab._active_batches["b_test"] = {
                "client_id": "FC-FAIL1@gpt",
                "account_key": "FC-FAIL1",
                "email": "f1@example.com",
                "task_ids": [t_part[1]["id"]],
            }
            tab._on_hosted_event({
                "client_id": "FC-FAIL1@gpt",
                "type": "gpt_task_status",
                "message": {
                    "batch_id": "b_test",
                    "task_id": t_part[1]["id"],
                    "status": "failed",
                    "reason": "quota_exceeded",
                    "hard_stop": True,
                    "error": "触发 ChatGPT 图像生成配额上限",
                },
            })
            tab._is_running = False
            tab._active_batches.clear()

            from models.gpt_image_model import QUOTA_DEFAULT_COOLDOWN_HOURS
            cool = tab.model.get_account_cooldown("FC-FAIL1")
            assert cool is not None and cool["cooldown_hours"] == QUOTA_DEFAULT_COOLDOWN_HOURS
            base_ts = float(cool["marked_ts"])
            assert tab.model.get_account_cooldown("f1@example.com", now_ts=base_ts + 23.5 * 3600) is not None
            assert tab.model.get_account_cooldown("FC-FAIL1", now_ts=base_ts + 24.1 * 3600) is None

            elig_ok, elig_cool = tab._eligible_online_clients()
            assert [c["client_id"] for c in elig_ok] == ["FC-OK1@gpt"]
            assert [c["client_id"] for c in elig_cool] == ["FC-FAIL1@gpt"]

            reloaded = GptImageModel(cm.workspace_dir)
            assert reloaded.get_account_cooldown("FC-FAIL1", now_ts=base_ts + 3600) is not None
        finally:
            tab.cleanup()
            tab.close()
            ps.stop()

        # 4) 分批数量持久化（GPT & 故事视频 & WaveRunConfigDialog 预览）
        m_cfg = GptImageModel(d / "wave_cfg")
        m_cfg.update_settings(wave_size=6, wave_connect_timeout_sec=45, auto_close_wave=False)
        m_cfg2 = GptImageModel(d / "wave_cfg")
        assert m_cfg2.settings["wave_size"] == 6
        assert m_cfg2.settings["wave_connect_timeout_sec"] == 45
        assert m_cfg2.settings["auto_close_wave"] is False

        dlg_gpt = WaveRunConfigDialog(
            groups=["默认"],
            checked_count=0,
            total_count=10,
            platform_label="GPT 生图",
            default_wave_size=m_cfg2.settings["wave_size"],
            pending_tasks_count=1,
        )
        assert dlg_gpt.spin_wave_size.value() == 6
        assert "仅开 1 个浏览器" in dlg_gpt.lbl_wave_preview.text()
        dlg_gpt.close()

        cm.story_wave_size = 6
        cm.save()
        cm2 = ConfigManager(d / "cfg")
        assert cm2.story_wave_size == 6
        dlg_story = StoryDualWaveConfigDialog(
            groups=["默认"],
            checked_count=0,
            total_count=10,
            default_wave_size=cm2.story_wave_size,
        )
        assert dlg_story.spin_wave_size.value() == 6
        dlg_story.close()

        # 5) BrowserWaveScheduler 根据当前待执行任务数动态限制启动浏览器数量
        bm = BrowserManagerModel(d / "bm_smart")
        profs = []
        for i in range(1, 11):
            profs.append(bm.add_profile({
                "browser_kind": "chrome",
                "exe_path": r"C:\Fake\chrome.exe",
                "user_data_dir": r"C:\Fake\UD",
                "profile_dir": f"Profile {i}",
                "email": f"u{i}@test.com",
                "gpt_url": f"https://chatgpt.com/?acc={i}",
            }))

        class _WaveSrv:
            def __init__(self):
                self.clients = []
            def get_online_clients(self, platform=None):
                return list(self.clients)

        wsrv = _WaveSrv()
        launched = []
        closed = []

        def fake_launch(p, url):
            launched.append(p["profile_dir"])
            wsrv.clients.append({"client_id": f"cid_{p['profile_dir']}", "email": p["email"], "platform": "chatgpt", "secondary_tab": False})
            return True, "ok"

        def fake_close(p, _s, cid):
            closed.append(p["profile_dir"])
            wsrv.clients = [c for c in wsrv.clients if c["client_id"] != cid]
            return True, "ok"

        sched = BrowserWaveScheduler(bm, wsrv, launcher_fn=fake_launch, closer_fn=fake_close)
        done_flag = []

        def _pump_sched():
            deadline = time.monotonic() + 4.0
            while not done_flag and time.monotonic() < deadline:
                app.processEvents()
                time.sleep(0.01)

        # Case 5A: wave_size=6 但只有 1 个任务 -> 只开 1 个浏览器
        launched.clear(); closed.clear(); done_flag.clear()
        rem_tasks = [1]
        def on_ready_1(_wi, _tw, cids, _wp):
            assert len(cids) == 1, cids
            rem_tasks[0] = 0
            sched.notify_wave_tasks_done(stop_after_close=False)
        sched.wave_ready.connect(on_ready_1)
        sched.all_finished.connect(lambda _ok, _m: done_flag.append(True))
        assert sched.start(profs, wave_size=6, platform="chatgpt", stagger_sec=0.01, connect_timeout_sec=2.0, auto_close_wave=True, cooldown_sec=0.02, max_browsers_fn=lambda: rem_tasks[0])
        _pump_sched()
        assert len(done_flag) == 1
        assert len(launched) == 1, f"Expected 1 browser for 1 task, got {launched}"

        # Case 5B: wave_size=6，8 个任务 -> 第 1 批开 6 个，第 2 批剩 2 任务只开 2 个
        sched2 = BrowserWaveScheduler(bm, wsrv, launcher_fn=fake_launch, closer_fn=fake_close)
        launched.clear(); closed.clear(); done_flag.clear(); wsrv.clients.clear()
        wave_counts = []
        rem8 = [8]
        def on_ready_8(_wi, _tw, cids, _wp):
            wave_counts.append(len(cids))
            rem8[0] = max(0, rem8[0] - len(cids))
            sched2.notify_wave_tasks_done(stop_after_close=(rem8[0] <= 0))
        sched2.wave_ready.connect(on_ready_8)
        sched2.all_finished.connect(lambda _ok, _m: done_flag.append(True))
        assert sched2.start(profs, wave_size=6, platform="chatgpt", stagger_sec=0.01, connect_timeout_sec=2.0, auto_close_wave=True, cooldown_sec=0.02, max_browsers_fn=lambda: rem8[0])
        _pump_sched()
        assert len(done_flag) == 1
        assert wave_counts == [6, 2], f"Expected [6, 2], got {wave_counts}"
        assert len(launched) == 8

    print("PASS - Test 7: v1.6.1 green/yellow/white dots, Ctrl+wheel zoom, 18h cooldown & task-capped wave")


def test_8_v162_rework_regenerated_badges_and_filters(app: QApplication):
    """v1.6.2：返修重刷后全局识别「✨ 返修新图」、左侧/表格/看图过滤，以及「✅ 通过」后自动消除标记（不污染文件名）。"""
    import time
    from PyQt6.QtCore import Qt
    from models.gpt_image_model import GPT_PROJECT_SUBDIRS, GPT_STAGE_ASSETS
    from views.gpt_image_review_dialog import GptImageReviewDialog, _GptReviewCard

    with tempfile.TemporaryDirectory() as tmp:
        d = Path(tmp)
        cm = ConfigManager(d / "cfg_v162")
        ps = PluginServer(port=0)
        tab = GptImageTabWidget(ps, cm)
        try:
            root_dir = d / "gpt_root"
            tab.model.set_projects_root_dir(root_dir)

            # 1) 创建两个大任务：P_Clean（无返修）和 P_Rework（asset_a 返修重刷，asset_b 正常）
            t_clean = tab.model.add_tasks([
                {"project_name": "P_Clean", "stage": GPT_STAGE_ASSETS, "name": "clean_one", "prompt": "c1"},
            ])[0]
            tab.model.save_generated_images(t_clean["id"], [_data_url_png()])

            added = tab.model.add_tasks([
                {"project_name": "P_Rework", "stage": GPT_STAGE_ASSETS, "name": "asset_a", "prompt": "a1"},
                {"project_name": "P_Rework", "stage": GPT_STAGE_ASSETS, "name": "asset_b", "prompt": "b1"},
            ])
            id_a, id_b = added[0]["id"], added[1]["id"]
            tab.model.save_generated_images(id_a, [_data_url_png()])
            tab.model.save_generated_images(id_b, [_data_url_png()])

            # 初次生成：无返修新图标记，表格名称不被污染
            sums0 = {s["project_name"]: s for s in tab.model.list_projects_summary()}
            assert sums0["P_Rework"]["total_rework_regenerated"] == 0, sums0["P_Rework"]
            assert tab.model.is_task_rework_regenerated(tab.model.get_task(id_a))[0] is False

            # 2) 移入返修（空槽状态：未重刷，尚不是“返修新图”）
            tab.model.set_task_review(id_a, review_status="rework", review_note="面部再柔和一些")
            tab.model.rework_task(id_a, clear_review_note=True)
            t_a_slot = tab.model.get_task(id_a)
            assert int(t_a_slot.get("rework_count") or 0) == 1
            assert tab.model.is_task_rework_regenerated(t_a_slot)[0] is False

            # 3) 返修重刷出新图 -> 磁盘文件名保持 asset_a.png 不变，但自动标为 ✨ 返修新图
            saved_a = tab.model.save_generated_images(id_a, [_data_url_png()])
            assert Path(saved_a[0]).name == "asset_a.png", saved_a
            t_a_new = tab.model.get_task(id_a)
            assert t_a_new["rework_review_pending"] is True
            is_rw, arch_cnt = tab.model.is_task_rework_regenerated(t_a_new)
            assert is_rw is True and arch_cnt >= 1, (is_rw, arch_cnt)

            sums1 = {s["project_name"]: s for s in tab.model.list_projects_summary()}
            assert sums1["P_Rework"]["total_rework_regenerated"] == 1
            assert "asset_a" in sums1["P_Rework"]["rework_regenerated_names"]
            assert sums1["P_Clean"]["total_rework_regenerated"] == 0

            # 4) GPT 生图页 UI 展示与筛选
            tab.refresh_all()
            proj_items = {
                tab.list_projects.item(i).data(Qt.ItemDataRole.UserRole): tab.list_projects.item(i)
                for i in range(tab.list_projects.count())
            }
            assert "✨1返修新图" in proj_items["P_Rework"].text()
            assert int(proj_items["P_Rework"].data(Qt.ItemDataRole.UserRole + 2) or 0) == 1
            assert "返修新图" not in proj_items["P_Clean"].text()

            # 下拉筛选「✨ 有返修新图」
            idx_rw_flt = tab.combo_project_filter.findData("reworked_new")
            assert idx_rw_flt >= 0
            tab.combo_project_filter.setCurrentIndex(idx_rw_flt)
            app.processEvents()
            assert [
                tab.list_projects.item(i).data(Qt.ItemDataRole.UserRole)
                for i in range(tab.list_projects.count())
            ] == ["P_Rework"]

            # 勾选右侧表格「✨返修新图」只留 asset_a 一行
            tab._current_project_name = "P_Rework"
            tab.chk_only_reworked_new.setChecked(True)
            tab.refresh_table()
            assert tab.tbl_tasks.rowCount() == 1
            assert tab.tbl_tasks.item(0, 3).text() == "✨ asset_a"
            assert "✨ 返修新图" in tab.tbl_tasks.item(0, 7).text()

            # 5) 「看图与返修」弹窗角标、过滤与点击「✅ 通过」消除标记
            rev = GptImageReviewDialog(tab.model, initial_project="P_Rework", initial_stage=GPT_STAGE_ASSETS, parent=tab)
            rev.show()
            app.processEvents()
            rev.chk_only_rework_new.setChecked(True)
            app.processEvents()
            assert rev.list_projects.count() == 1
            assert "✨1返修新图" in rev.list_projects.item(0).text()
            cards = rev.gal_container.findChildren(_GptReviewCard)
            assert len(cards) == 1
            rev._selected_key = cards[0].entry_key
            rev._apply_status("approved")
            app.processEvents()
            assert rev.list_projects.count() == 0
            rev.close()

            sums2 = {s["project_name"]: s for s in tab.model.list_projects_summary()}
            assert sums2["P_Rework"]["total_rework_regenerated"] == 0

            # 6) 纯磁盘目录（无队列任务）只要 `返修/` 有同主干旧图也能自动识别并支持通过消除
            for sub in GPT_PROJECT_SUBDIRS:
                (root_dir / "ProjDiskRework" / sub).mkdir(parents=True, exist_ok=True)
            disk_img = root_dir / "ProjDiskRework" / "02_资产库_Batch1" / "hero_disk.png"
            disk_old_dir = root_dir / "ProjDiskRework" / "02_资产库_Batch1" / "返修"
            disk_old_dir.mkdir(parents=True, exist_ok=True)
            Image.new("RGB", (64, 64), (10, 200, 10)).save(disk_img)
            Image.new("RGB", (64, 64), (200, 10, 10)).save(disk_old_dir / "hero_disk.png")

            assert tab.model.is_disk_image_rework_regenerated("ProjDiskRework", GPT_STAGE_ASSETS, str(disk_img)) == (True, 1)
            sums3 = {s["project_name"]: s for s in tab.model.list_projects_summary()}
            assert sums3["ProjDiskRework"]["total_rework_regenerated"] == 1
            tab.model.set_disk_image_review("ProjDiskRework", GPT_STAGE_ASSETS, str(disk_img), review_status="approved")
            assert tab.model.is_disk_image_rework_regenerated("ProjDiskRework", GPT_STAGE_ASSETS, str(disk_img)) == (False, 1)
            sums4 = {s["project_name"]: s for s in tab.model.list_projects_summary()}
            assert sums4["ProjDiskRework"]["total_rework_regenerated"] == 0
        finally:
            tab.cleanup()
            tab.close()
            ps.stop()

    print("PASS - Test 8: v1.6.2 reworked-image tracking, badges, filters & approval clearing")


def test_9_v163_wave_multi_task_global_60_fair_and_daily_quota(app):
    import time
    from datetime import date, timedelta
    from PyQt6.QtCore import QObject, QTimer, pyqtSignal
    from models.gpt_image_model import GPT_STAGE_ASSETS

    def _pump_local(ms=15):
        done = []
        t = QTimer()
        t.setSingleShot(True)
        t.timeout.connect(lambda: done.append(True))
        t.start(max(5, int(ms)))
        while not done:
            app.processEvents()

    class _FakeSrv(QObject):
        hosted_event_signal = pyqtSignal(dict)
        clients_changed = pyqtSignal()

        def __init__(self):
            super().__init__()
            self.clients_list = []
            self.rpc_calls = []

        def get_online_clients(self, platform=None):
            if platform == "chatgpt":
                return [dict(c) for c in self.clients_list if c.get("platform") in ("chatgpt", "gpt") and not c.get("secondary_tab")]
            return [dict(c) for c in self.clients_list]

        def get_client(self, cid):
            return next((c for c in self.clients_list if c.get("client_id") == cid), None)

        def send_rpc_action(self, cid, action, params):
            self.rpc_calls.append((cid, action, params))
            return True

        def send_gpt_tasks_to_client(self, cid, batch_id, tasks, settings=None):
            self.rpc_calls.append((cid, "gpt_run_batch", {"batch_id": batch_id, "tasks": list(tasks), "settings": settings or {}}))
            return True

    with tempfile.TemporaryDirectory() as tmp:
        d = Path(tmp)
        root_dir = d / "GPT_Root"
        (root_dir / "Proj163" / "02_资产库_Batch1").mkdir(parents=True, exist_ok=True)
        ws = d / "ws"
        ws.mkdir(parents=True, exist_ok=True)
        cm = ConfigManager(d / "cfg")
        bm = BrowserManagerModel(ws)

        # 1) Daily quota persistence, limit enforcement & midnight date rollover
        gm = GptImageModel(ws)
        gm.set_projects_root_dir(str(root_dir))
        today_s = gm.today_str()
        tomorrow_s = (date.today() + timedelta(days=1)).isoformat()
        acct = {"client_id": "FC-Q1", "instance_id": "IID-Q1", "email": "q1@test.com", "platform": "chatgpt"}
        assert gm.get_account_today_count(acct, date_str=today_s) == 0
        for _ in range(3):
            gm.record_account_success(acct, date_str=today_s)
        gm_reload = GptImageModel(ws)
        assert gm_reload.get_account_today_count(acct, date_str=today_s) == 3
        assert gm_reload.is_account_today_exhausted(acct, 3, date_str=today_s) is True
        assert gm_reload.is_account_today_exhausted(acct, 3, date_str=tomorrow_s) is False
        info = gm_reload.get_account_today_usage_info(acct, date_str=today_s)
        assert info and info["count"] == 3 and info.get("last_at")
        gm_reload.clear_today_usage(date_str=today_s)
        assert gm_reload.get_account_today_count(acct, date_str=today_s) == 0

        # 2) Wave Mode assigns up to max_tasks_per_account=3 per account & requeues unstarted/failed on error
        srv = _FakeSrv()
        mw = type("_MW", (), {"workspace_dir": str(ws), "browser_manager_model": bm, "browser_manager_tab": None})()
        tab = GptImageTabWidget(srv, config_manager=cm, main_window=mw)
        try:
            def _flush_dispatch():
                deadline = time.monotonic() + 3.0
                while time.monotonic() < deadline:
                    app.processEvents()
                    if not tab._prep_in_flight:
                        if tab._stagger_queue:
                            tab._stagger_timer.stop()
                            while tab._stagger_queue:
                                tab._send_next_staggered_dispatch()
                        break
                    time.sleep(0.01)

            tab.model.set_projects_root_dir(str(root_dir))
            tab.model.update_settings(gpt_quota_mode="fixed", max_tasks_per_account=3, max_concurrent=6, auto_collage_over_3=True)
            tab._load_settings_to_ui()
            tab.spin_max_per_acc.setValue(3)
            tab.spin_batch_concurrency.setValue(6)
            idx_gl = tab.combo_run_scope.findData("global_all")
            if idx_gl >= 0:
                tab.combo_run_scope.setCurrentIndex(idx_gl)
            wave_tasks = tab.model.add_tasks([
                {
                    "project_name": "Proj163",
                    "stage": GPT_STAGE_ASSETS,
                    "name": f"w_{i:02d}",
                    "prompt": f"prompt {i}",
                    "size": "16:9",
                }
                for i in range(1, 7)
            ])
            assert len(wave_tasks) == 6
            tab.refresh_all()

            srv.clients_list = [
                {"client_id": "FC-W1", "instance_id": "IW1", "email": "w1@test.com", "platform": "chatgpt", "page_ready": True, "secondary_tab": False},
                {"client_id": "FC-W2", "instance_id": "IW2", "email": "w2@test.com", "platform": "chatgpt", "page_ready": True, "secondary_tab": False},
            ]
            tab._wave_active = True
            tab._wave_scheduler = type("_FakeSched", (), {
                "is_active": lambda _s: True,
                "notify_wave_tasks_done": lambda *_a, **_k: None,
                "stop": lambda _s: None,
            })()
            tab._wave_ready_cids = {"FC-W1", "FC-W2"}
            tab._wave_dispatch(1, 1)
            _flush_dispatch()

            w_calls = [c for c in srv.rpc_calls if c[1] == "gpt_run_batch"]
            assert len(w_calls) == 2, f"Expected 2 batches (1 per wave browser), got {len(w_calls)}"
            w1_batch = next(c[2] for c in w_calls if c[0] == "FC-W1")
            w2_batch = next(c[2] for c in w_calls if c[0] == "FC-W2")
            assert len(w1_batch["tasks"]) == 3 and len(w2_batch["tasks"]) == 3

            # Browser W1 fails on task 1 -> tasks 2 & 3 were unstarted and must return to pending (and task 1 retries < 3)
            w1_tid0 = w1_batch["tasks"][0]["task_id"]
            srv.hosted_event_signal.emit({
                "client_id": "FC-W1",
                "type": "gpt_task_status",
                "message": {"batch_id": w1_batch["batch_id"], "task_id": w1_tid0, "status": "failed", "error": "temporary network glitch", "reason": "network_glitch"},
            })
            srv.hosted_event_signal.emit({
                "client_id": "FC-W1",
                "type": "gpt_batch_finished",
                "message": {"batch_id": w1_batch["batch_id"], "results": [{"task_id": w1_tid0, "status": "failed"}]},
            })
            _pump_local(30)
            for t_sub in w1_batch["tasks"]:
                assert tab.model.get_task(t_sub["task_id"])["status"] == "pending"

            tab.on_stop_run()
            tab.stop_gpt_wave()
            tab._active_batches.clear()
            tab._stagger_queue.clear()
            tab._finish_gpt_run()

            # 3) Global Start fairness across 60 accounts x 3 tasks = 180 tasks (zero accounts skipped)
            srv.rpc_calls.clear()
            tab.model.tasks.clear()
            tab.model.clear_today_anomalies()
            tab.model.clear_today_usage()
            tab.model.update_settings(gpt_quota_mode="fixed", max_tasks_per_account=3, max_concurrent=6)
            tab._load_settings_to_ui()
            tab.spin_max_per_acc.setValue(3)
            tab.spin_batch_concurrency.setValue(6)

            tab.model.add_tasks([
                {
                    "project_name": "Proj163",
                    "stage": GPT_STAGE_ASSETS,
                    "name": f"g_{i:03d}",
                    "prompt": f"global prompt {i}",
                    "size": "16:9",
                }
                for i in range(1, 181)
            ])
            srv.clients_list = [
                {
                    "client_id": f"FC-G{idx:02d}",
                    "instance_id": f"IID-G{idx:02d}",
                    "email": f"g{idx:02d}@test.com",
                    "platform": "chatgpt",
                    "page_ready": True,
                    "secondary_tab": False,
                }
                for idx in range(1, 61)
            ]
            tab.refresh_all()

            dispatched_total = tab.on_start_run(silent=True)
            assert dispatched_total > 0
            sample_data_url = _data_url_png((80, 140, 200), size=(16, 16))
            per_acc_done = {f"FC-G{idx:02d}": 0 for idx in range(1, 61)}
            safety = 0
            while safety < 500:
                safety += 1
                _flush_dispatch()
                pending_rpcs = [c for c in srv.rpc_calls if c[1] == "gpt_run_batch"]
                srv.rpc_calls.clear()
                if not pending_rpcs and not tab._active_batches and not tab._prep_in_flight:
                    break
                for cid, _act, params in pending_rpcs:
                    b_id = params["batch_id"]
                    b_tasks = list(params["tasks"])
                    for bt in b_tasks:
                        srv.hosted_event_signal.emit({
                            "client_id": cid,
                            "type": "gpt_task_result",
                            "message": {
                                "batch_id": b_id,
                                "task_id": bt["task_id"],
                                "images": [{"data_url": sample_data_url}],
                            },
                        })
                        per_acc_done[cid] += 1
                    srv.hosted_event_signal.emit({
                        "client_id": cid,
                        "type": "gpt_batch_finished",
                        "message": {"batch_id": b_id, "results": [{"task_id": x["task_id"], "status": "success"} for x in b_tasks]},
                    })
                    _pump_local(10)
                dt = getattr(tab, "_dispatch_timer", None)
                if dt and dt.isActive():
                    dt.stop()
                    tab._dispatch_next_gpt_batch()
                elif not tab._active_batches and not tab._prep_in_flight and tab._is_running:
                    tab._dispatch_next_gpt_batch()
                _pump_local(10)

            assert sum(per_acc_done.values()) == 180, f"Expected 180 done, got {sum(per_acc_done.values())}"
            assert min(per_acc_done.values()) == 3 and max(per_acc_done.values()) == 3, (
                f"Every one of 60 accounts must hit 3 tasks: min={min(per_acc_done.values())} max={max(per_acc_done.values())}"
            )
            eligible, anom_skipped = tab._eligible_online_clients()
            assert len(eligible) == 0 and len(anom_skipped) == 0 and tab._last_client_filter_stats["quota_done"] == 60, (
                f"All 60 maxed accounts should be filtered by daily quota: {len(eligible)}/{len(anom_skipped)}/{tab._last_client_filter_stats}"
            )
        finally:
            tab.cleanup()
            tab.close()

    print("PASS - Test 9: v1.6.3 wave 3-task batches, requeue, 60-account fairness & persistent daily quota")


def test_10_v166_gpt_project_story_video_stage_badge(app: QApplication):
    """v1.6.6：GPT 生图大任务列表自动识别已分配到「🎬 故事视频」的项目、筛选、手动标记持久化与双页签联动。"""
    import time
    from PyQt6.QtCore import Qt
    from models.gpt_image_model import (
        GPT_PROJECT_SUBDIRS,
        GPT_STAGE_ASSETS,
        GPT_STAGE_KEYFRAMES,
        GptImageModel,
        match_gpt_project_to_story,
    )
    from models.story_project_model import scan_story_root
    from views.gpt_image_review_dialog import GptImageReviewDialog
    from views.story_video_tab import StoryVideoTabWidget

    def _make_story_seg(proj_dir: Path, seg_name: str, with_video: bool = False):
        sd = proj_dir / seg_name
        sd.mkdir(parents=True, exist_ok=True)
        (sd / f"{seg_name}.txt").write_text("prompt text", encoding="utf-8")
        Image.new("RGB", (32, 32), (20, 80, 160)).save(sd / "@image1_kf.png")
        if with_video:
            vdir = proj_dir / "videos"
            vdir.mkdir(parents=True, exist_ok=True)
            # > 10KB valid dummy video
            (vdir / f"{seg_name}.mp4").write_bytes(b"\x00" * 16384)

    with tempfile.TemporaryDirectory() as tmp:
        d = Path(tmp)
        (d / "cfg_v166").mkdir(parents=True, exist_ok=True)
        cm = ConfigManager(d / "cfg_v166")
        gpt_root = d / "gpt_projects"
        story_root = d / "story_videos"
        gpt_root.mkdir(parents=True, exist_ok=True)
        story_root.mkdir(parents=True, exist_ok=True)
        cm.story_root_dir = str(story_root.resolve())
        cm.save()

        ps = PluginServer(port=0)
        story_tab = StoryVideoTabWidget(ps, cm)
        tab = GptImageTabWidget(ps, cm)
        story_tab.story_projects_reloaded.connect(tab.on_story_projects_updated)

        try:
            tab.model.set_projects_root_dir(gpt_root)

            # 4 个 GPT 大任务：
            # 1) P_InProg: 故事视频里 1/2 段完成（精确同名）
            # 2) P_Done: 故事视频里 2/2 段全完（故事目录带序号前缀 `01_`）
            # 3) P_PendingStory: 仅创建在 GPT，尚未分配到故事视频（稍后测手动标记）
            # 4) P_AssetsOnly: 只有绿幕资产，尚未进故事视频
            p_inprog = "T000101-修女救孤女"
            p_done = "T000102-修车男逆袭"
            p_manual = "T000103-手工标记测试"
            p_plain = "T000104-未进视频项目"

            tab.model.add_tasks([
                {"project_name": p_inprog, "stage": GPT_STAGE_ASSETS, "name": "A1", "prompt": "a1"},
                {"project_name": p_inprog, "stage": GPT_STAGE_KEYFRAMES, "name": "K1", "prompt": "k1"},
                {"project_name": p_done, "stage": GPT_STAGE_KEYFRAMES, "name": "K1", "prompt": "k2"},
                {"project_name": p_manual, "stage": GPT_STAGE_ASSETS, "name": "A1", "prompt": "a3"},
                {"project_name": p_plain, "stage": GPT_STAGE_ASSETS, "name": "A1", "prompt": "a4"},
            ])

            # 在故事视频目录中准备 2 个已进入视频阶段的项目
            sp1 = story_root / p_inprog
            _make_story_seg(sp1, "EP01_SC01_SEG01_0-10s_10s_开场", with_video=True)
            _make_story_seg(sp1, "EP01_SC01_SEG02_10-20s_10s_冲突", with_video=False)

            sp2 = story_root / f"01_{p_done}"
            _make_story_seg(sp2, "EP01_SC01_SEG01_0-10s_10s_第一段", with_video=True)
            _make_story_seg(sp2, "EP01_SC01_SEG02_10-20s_10s_第二段", with_video=True)

            # 1) 故事视频重载 -> 通过信号自动刷新 GPT 生图左侧大任务列表
            story_tab.reload_story_projects(from_watcher=False)
            app.processEvents()

            items_by_name = {
                tab.list_projects.item(i).data(Qt.ItemDataRole.UserRole): tab.list_projects.item(i)
                for i in range(tab.list_projects.count())
            }
            assert set(items_by_name.keys()) == {p_inprog, p_done, p_manual, p_plain}

            # 验证精确匹配（1/2 做视频中）
            it_inprog = items_by_name[p_inprog]
            st_inprog = it_inprog.data(Qt.ItemDataRole.UserRole + 3)
            assert st_inprog["in_story"] is True and st_inprog["source"] == "auto"
            assert st_inprog["done"] == 1 and st_inprog["total"] == 2 and st_inprog["completed"] is False
            assert it_inprog.text().startswith(f"🎬 {p_inprog}")
            assert "🎬做视频(1/2)" in it_inprog.text()

            # 验证带序号前缀匹配（2/2 视频全完）
            it_done = items_by_name[p_done]
            st_done = it_done.data(Qt.ItemDataRole.UserRole + 3)
            assert st_done["in_story"] is True and st_done["source"] == "auto"
            assert st_done["done"] == 2 and st_done["total"] == 2 and st_done["completed"] is True
            assert it_done.text().startswith(f"🎬 {p_done}")
            assert "🎬视频完(2/2)" in it_done.text()

            # 验证未分配到故事视频的项目保持无 🎬 标记
            it_plain = items_by_name[p_plain]
            st_plain = it_plain.data(Qt.ItemDataRole.UserRole + 3)
            assert st_plain["in_story"] is False
            assert "🎬" not in it_plain.text()

            # 2) 下拉筛选：「🎬 已进视频」与「⏳ 未进视频」
            idx_in = tab.combo_project_filter.findData("in_story")
            idx_not = tab.combo_project_filter.findData("not_in_story")
            assert idx_in >= 0 and idx_not >= 0
            tab.combo_project_filter.setCurrentIndex(idx_in)
            app.processEvents()
            shown_in = {
                tab.list_projects.item(i).data(Qt.ItemDataRole.UserRole)
                for i in range(tab.list_projects.count())
            }
            assert shown_in == {p_inprog, p_done}, shown_in

            tab.combo_project_filter.setCurrentIndex(idx_not)
            app.processEvents()
            shown_not = {
                tab.list_projects.item(i).data(Qt.ItemDataRole.UserRole)
                for i in range(tab.list_projects.count())
            }
            assert shown_not == {p_manual, p_plain}, shown_not

            tab.combo_project_filter.setCurrentIndex(tab.combo_project_filter.findData("all"))
            app.processEvents()

            # 3) 手动标记与取消标记持久化验证
            assert tab.model.set_project_story_marked(p_manual, True) is True
            tab.refresh_projects_list(force_story_refresh=False)
            reloaded_model = GptImageModel(d / "cfg_v166")
            assert reloaded_model.is_project_story_marked(p_manual) is True
            assert reloaded_model.is_project_story_marked(p_plain) is False

            items_after_manual = {
                tab.list_projects.item(i).data(Qt.ItemDataRole.UserRole): tab.list_projects.item(i)
                for i in range(tab.list_projects.count())
            }
            assert "🎬已进视频(手动)" in items_after_manual[p_manual].text()
            assert items_after_manual[p_manual].data(Qt.ItemDataRole.UserRole + 3)["source"] == "manual"

            # 4) 看图与返修工作台左侧大任务列表同样显示 🎬 标记
            rev = GptImageReviewDialog(tab.model, initial_project=p_inprog, parent=tab)
            rev_items = {
                rev.list_projects.item(i).data(Qt.ItemDataRole.UserRole): rev.list_projects.item(i)
                for i in range(rev.list_projects.count())
            }
            assert "🎬做视频(1/2)" in rev_items[p_inprog].text()
            assert "🎬视频完(2/2)" in rev_items[p_done].text()
            assert "🎬已进视频" in rev_items[p_manual].text()
            assert "🎬" not in rev_items[p_plain].text()
            rev.close()

            # 5) 取消手动标记并验证故事视频跳转 helper
            assert tab.model.set_project_story_marked(p_manual, False) is False
            assert GptImageModel(d / "cfg_v166").is_project_story_marked(p_manual) is False
            assert story_tab.select_project_by_dir(str(sp2)) is True
            assert story_tab.current_project and Path(story_tab.current_project["dir"]).resolve() == sp2.resolve()

            # 6) 同根目录防误判：如果 GPT 根目录与故事视频根目录重合，仅含 GPT 5 大子目录的项目绝不误标为已进视频
            shared_root = d / "shared_same_root"
            gpt_only_proj = shared_root / "01_仅生图未进视频"
            for sub in GPT_PROJECT_SUBDIRS:
                (gpt_only_proj / sub).mkdir(parents=True, exist_ok=True)
            Image.new("RGB", (32, 32), (0, 255, 0)).save(gpt_only_proj / "02_资产库_Batch1" / "A1.png")
            scanned_shared = scan_story_root(shared_root)
            assert match_gpt_project_to_story(
                "01_仅生图未进视频", scanned_shared, gpt_project_dir=gpt_only_proj
            ) is None
            # 一旦在该目录内真正创建了分镜文件夹，则立即准确识别！
            _make_story_seg(gpt_only_proj, "EP01_SC01_SEG01_0-8s_8s_实拍段", with_video=False)
            scanned_shared2 = scan_story_root(shared_root)
            matched_shared = match_gpt_project_to_story(
                "01_仅生图未进视频", scanned_shared2, gpt_project_dir=gpt_only_proj
            )
            assert matched_shared is not None and matched_shared["total"] == 1 and matched_shared["done"] == 0
        finally:
            tab.cleanup()
            tab.close()
            story_tab.close()
            ps.stop()

    print("PASS - Test 10: v1.6.6 GPT project Story Video stage badge, filters, manual mark & live sync")


def test_11_v1612_consecutive_failure_threshold_and_wave_settings_persistence(app: QApplication):
    """v1.6.12:
    1) Non-quota single-task failures (e.g. content_refusal / upload_failed) mark only that task failed
       and DO NOT cooldown/stop the browser until consecutive failures reach configurable threshold;
       a single successful generation resets consecutive failure count to 0.
    2) Explicit quota_exceeded / logged_out immediately stops & 18h-cooldowns the browser.
    3) All GPT wave & toolbar parameters (wave_browser_group, run_scope, wave_size, timeout,
       auto_close_wave, max_consecutive_fails) persist across reloads, including WaveRunConfigDialog
       save-only flow, and dispatch payloads pass max_consecutive_fails + initial_consecutive_fails.
    """
    from models.config_manager import ConfigManager
    from models.gpt_image_model import GptImageModel, GPT_STAGE_ASSETS
    from services.plugin_server import PluginServer
    from views.browser_manager_tab import WaveRunConfigDialog
    from views.gpt_image_tab import GptImageTabWidget
    from views.story_video_tab import StoryDualWaveConfigDialog

    with tempfile.TemporaryDirectory() as tmp:
        d = Path(tmp)
        cm = ConfigManager(d / "ws")

        # 1) Full GPT settings persistence (incl. wave_browser_group, run_scope, max_consecutive_fails)
        m1 = GptImageModel(cm.workspace_dir)
        m1.update_settings(
            wave_browser_group="GPT分组",
            browser_group="GPT分组",
            wave_size=8,
            wave_connect_timeout_sec=120,
            auto_close_wave=False,
            run_scope="global_keyframes",
            max_consecutive_fails=4,
            max_tasks_per_account=5,
            batch_concurrency=4,
        )
        m2 = GptImageModel(cm.workspace_dir)
        assert m2.settings["wave_browser_group"] == "GPT分组"
        assert m2.settings["browser_group"] == "GPT分组"
        assert m2.settings["wave_size"] == 8
        assert m2.settings["wave_connect_timeout_sec"] == 120
        assert m2.settings["auto_close_wave"] is False
        assert m2.settings["run_scope"] == "global_keyframes"
        assert m2.settings["max_consecutive_fails"] == 4

        # 2) WaveRunConfigDialog GPT custom scope + max_consecutive_fails + save_only
        dlg = WaveRunConfigDialog(
            groups=["默认分组", "GPT分组"],
            checked_count=2,
            total_count=10,
            platform_label="GPT 生图",
            default_group="GPT分组",
            default_wave_size=8,
            default_timeout=120,
            default_auto_close=False,
            scope_options=list(GptImageTabWidget._RUN_SCOPE_OPTIONS),
            default_scope="global_keyframes",
            show_max_consecutive_fails=True,
            default_max_consecutive_fails=4,
            group_counts={"默认分组": 4, "GPT分组": 6},
            pending_tasks_count=12,
        )
        assert dlg.spin_wave_size.value() == 8
        assert dlg.spin_timeout.value() == 120
        assert dlg.chk_auto_close.isChecked() is False
        assert dlg.spin_max_consec_fails is not None and dlg.spin_max_consec_fails.value() == 4
        assert dlg.combo_scope.currentData() == "global_keyframes"
        assert dlg.combo_pool.currentData() == "GRP::GPT分组"
        dlg.spin_max_consec_fails.setValue(5)
        dlg.spin_wave_size.setValue(4)
        dlg._on_save_only()
        vals = dlg.values()
        assert vals["save_only"] is True
        assert vals["max_consecutive_fails"] == 5
        assert vals["wave_size"] == 4
        assert vals["group_name"] == "GPT分组"
        assert vals["scope"] == "global_keyframes"
        dlg.close()

        # StoryDualWaveConfigDialog save_only check
        sdlg = StoryDualWaveConfigDialog(
            groups=["默认分组", "Flow分组"],
            checked_count=0,
            total_count=6,
            default_wave_size=12,
            default_flow_wave_size=2,
        )
        sdlg._on_save_only()
        assert sdlg.values()["save_only"] is True
        sdlg.close()

        # 3) GptImageTabWidget reloads saved UI controls + stays <=1100px + consecutive failure logic
        ps = PluginServer(port=0)

        class _Sock:
            def __init__(self):
                self.sent = []
            def sendTextMessage(self, s):
                self.sent.append(json.loads(s))
            def peerAddress(self):
                class _A:
                    def toString(self): return "127.0.0.1"
                return _A()

        s_a, s_b, s_c = _Sock(), _Sock(), _Sock()
        ps.clients = {
            s_a: {"client_id": "FC-VA@gpt", "instance_id": "FC-VA", "email": "va@test.com", "platform": "chatgpt", "url": "https://chatgpt.com/", "status": "idle"},
            s_b: {"client_id": "FC-VB@gpt", "instance_id": "FC-VB", "email": "vb@test.com", "platform": "chatgpt", "url": "https://chatgpt.com/", "status": "idle"},
            s_c: {"client_id": "FC-VC@gpt", "instance_id": "FC-VC", "email": "vc@test.com", "platform": "chatgpt", "url": "https://chatgpt.com/", "status": "idle"},
        }
        tab = GptImageTabWidget(ps, cm)
        try:
            assert tab.minimumSizeHint().width() <= 1100, f"Width too large: {tab.minimumSizeHint().width()}"
            assert tab.spin_max_consec_fails.value() == 4
            assert tab.combo_run_scope.currentData() == "global_keyframes"

            # Set consecutive fail limit to 3 and verify persistence
            tab.spin_max_consec_fails.setValue(3)
            assert GptImageModel(cm.workspace_dir).settings["max_consecutive_fails"] == 3

            tab.model.set_output_dir(d / "gpt_out")
            added = tab.model.add_tasks([
                {"project_name": "P_Fail", "stage": GPT_STAGE_ASSETS, "name": f"T{i}", "prompt": f"prompt {i}"}
                for i in range(1, 9)
            ])
            tids = [t["id"] for t in added]

            # Browser A: 2 consecutive upload/timeout failures -> tasks marked failed, browser NOT cooled down!
            tab._is_running = True
            tab._active_batches["b_a"] = {
                "client_id": "FC-VA@gpt",
                "account_key": "FC-VA",
                "email": "va@test.com",
                "task_ids": [tids[0], tids[1], tids[2], tids[3]],
            }
            for k in range(4):
                tab.model.update_task(tids[k], status="running", assigned_client="FC-VA@gpt")

            for idx_fail in (0, 1):
                tab._on_hosted_event({
                    "client_id": "FC-VA@gpt",
                    "type": "gpt_task_status",
                    "message": {
                        "batch_id": "b_a",
                        "task_id": tids[idx_fail],
                        "status": "failed",
                        "reason": "upload_failed",
                        "hard_stop": False,
                        "consecutive_fails": idx_fail + 1,
                        "error": "参考图上传失败",
                    },
                })
            assert tab.model.get_task(tids[0])["status"] == "failed"
            assert tab.model.get_task(tids[1])["status"] == "failed"
            assert tab.model.get_task(tids[2])["status"] == "running"  # remaining tasks untouched!
            assert tab.model.get_account_cooldown("FC-VA") is None, "Must NOT cooldown browser after 2/3 runtime failures"

            # Task 3 succeeds on Browser A -> resets consecutive failure count to 0!
            tab._on_hosted_event({
                "client_id": "FC-VA@gpt",
                "type": "gpt_task_result",
                "message": {
                    "batch_id": "b_a",
                    "task_id": tids[2],
                    "images": [{"data_url": _data_url_png((50, 120, 200)), "ext": "png"}],
                },
            })
            assert tab.model.get_task(tids[2])["status"] == "success"
            assert tab._account_consecutive_fails.get("fc-va", 0) == 0

            # Task 4 fails (1st failure after reset) -> still NO cooldown!
            tab._on_hosted_event({
                "client_id": "FC-VA@gpt",
                "type": "gpt_task_status",
                "message": {
                    "batch_id": "b_a",
                    "task_id": tids[3],
                    "status": "failed",
                    "reason": "upload_failed",
                    "hard_stop": False,
                    "consecutive_fails": 1,
                    "error": "参考图上传失败",
                },
            })
            assert tab.model.get_account_cooldown("FC-VA") is None

            # Browser B with custom threshold = 2: 1st fail keeps going, 2nd consecutive fail stops & cooldowns!
            tab.spin_max_consec_fails.setValue(2)
            tab._active_batches["b_b"] = {
                "client_id": "FC-VB@gpt",
                "account_key": "FC-VB",
                "email": "vb@test.com",
                "task_ids": [tids[4], tids[5], tids[6]],
            }
            for k in (4, 5, 6):
                tab.model.update_task(tids[k], status="running", assigned_client="FC-VB@gpt")

            tab._on_hosted_event({
                "client_id": "FC-VB@gpt",
                "type": "gpt_task_status",
                "message": {
                    "batch_id": "b_b",
                    "task_id": tids[4],
                    "status": "failed",
                    "reason": "upload_failed",
                    "hard_stop": False,
                    "error": "参考图上传失败",
                },
            })
            assert tab.model.get_account_cooldown("FC-VB") is None
            assert tab.model.get_task(tids[5])["status"] == "running"

            # Verify dispatch settings carry max_consecutive_fails & initial_consecutive_fails!
            s_b.sent.clear()
            tab._send_single_dispatch(
                {
                    "client_id": "FC-VB@gpt",
                    "client_info": ps.clients[s_b],
                    "tasks": [{"task_id": tids[7], "name": "T8", "final_prompt": "p8", "upload_paths": []}],
                },
                {"max_consecutive_fails": 2, "timeout_ms": 300000},
            )
            sent_b = [m for m in s_b.sent if m.get("type") == "execute_gpt_tasks"]
            assert len(sent_b) == 1
            assert sent_b[0]["settings"]["max_consecutive_fails"] == 2
            assert sent_b[0]["settings"]["initial_consecutive_fails"] == 1

            # 2nd consecutive fail on Browser B -> NOW triggers cooldown & requeues unstarted task tids[6]!
            tab._on_hosted_event({
                "client_id": "FC-VB@gpt",
                "type": "gpt_task_status",
                "message": {
                    "batch_id": "b_b",
                    "task_id": tids[5],
                    "status": "failed",
                    "reason": "timeout",
                    "hard_stop": False,
                    "error": "等待 ChatGPT 出图超时",
                },
            })
            assert tab.model.get_account_cooldown("FC-VB") is not None
            assert tab.model.get_task(tids[6])["status"] == "pending"

            # Browser C: explicit quota_exceeded on 1st failure -> IMMEDIATELY stops & 18h cooldowns!
            tab._active_batches["b_c"] = {
                "client_id": "FC-VC@gpt",
                "account_key": "FC-VC",
                "email": "vc@test.com",
                "task_ids": [tids[7]],
            }
            tab.model.update_task(tids[7], status="running", assigned_client="FC-VC@gpt")
            tab._on_hosted_event({
                "client_id": "FC-VC@gpt",
                "type": "gpt_task_status",
                "message": {
                    "batch_id": "b_c",
                    "task_id": tids[7],
                    "status": "failed",
                    "reason": "quota_exceeded",
                    "hard_stop": True,
                    "error": "触发 ChatGPT 图像生成配额上限",
                },
            })
            assert tab.model.get_account_cooldown("FC-VC") is not None
        finally:
            tab._is_running = False
            tab._active_batches.clear()
            tab.cleanup()
            tab.close()
            ps.stop()

    print("PASS - Test 11: v1.6.12 consecutive failure threshold, quota hard-stop & full wave settings persistence")


def test_12_v1613_cooldown_clear_sync_pro_unlimited_settings_dialog_and_auto_retry(app: QApplication):
    """v1.6.13:
    1) Right-click cooldown clear in BrowserManagerTab completely clears GptImageModel.daily_anomalies +
       _account_consecutive_fails so GPT tab immediately recognizes the browser as eligible (and reverse sync works).
    2) Stale historical gpt_limit_today=50 NEVER causes bogus 'G 剩46'; normal accounts obey active daily limit (3).
    3) Paid/Pro GPT groups (configured via GptRunSettingsDialog) have unlimited quota, golden 'G Pro' pills,
       continuous streaming wave refill, and independent pro_max_consecutive_fails=5 threshold.
    4) Compact Row 2 layout stays <=1050px, full-capacity wave pool includes all untested+available+Pro accounts,
       and automatic failed-task retry rounds (default 1) kick off cleanly after wave completion.
    """
    import time
    from PyQt6.QtCore import Qt
    from models.browser_manager_model import BrowserManagerModel
    from models.config_manager import ConfigManager
    from models.gpt_image_model import GptImageModel, GPT_STAGE_ASSETS
    from services.plugin_server import PluginServer
    from views.browser_manager_tab import BrowserManagerTabWidget
    from views.gpt_image_tab import GptImageTabWidget, GptRunSettingsDialog
    from views.table_delegates import QuotaPillsDelegate

    with tempfile.TemporaryDirectory() as tmp:
        d = Path(tmp)
        cm = ConfigManager(d / "ws")
        bm = BrowserManagerModel(cm.workspace_dir)
        bm.add_group("普通GPT")
        bm.add_group("付费Pro")

        p_pro = bm.add_profile({
            "browser_kind": "brave",
            "exe_path": r"C:\Fake\brave.exe",
            "user_data_dir": r"C:\Fake\UD",
            "profile_dir": "Profile Pro",
            "display_name": "Pro号",
            "instance_id": "FC-PRO1",
            "email": "pro1@test.com",
            "groups": ["付费Pro"],
        })
        p_norm1 = bm.add_profile({
            "browser_kind": "brave",
            "exe_path": r"C:\Fake\brave.exe",
            "user_data_dir": r"C:\Fake\UD",
            "profile_dir": "Profile N1",
            "display_name": "普通1",
            "instance_id": "FC-N001",
            "email": "n1@test.com",
            "groups": ["普通GPT"],
        })
        p_norm2 = bm.add_profile({
            "browser_kind": "brave",
            "exe_path": r"C:\Fake\brave.exe",
            "user_data_dir": r"C:\Fake\UD",
            "profile_dir": "Profile N2",
            "display_name": "普通2",
            "instance_id": "FC-N002",
            "email": "n2@test.com",
            "groups": ["普通GPT"],
        })
        p_stale46 = bm.add_profile({
            "browser_kind": "brave",
            "exe_path": r"C:\Fake\brave.exe",
            "user_data_dir": r"C:\Fake\UD",
            "profile_dir": "Profile Stale",
            "display_name": "旧数据号",
            "instance_id": "FC-ST46",
            "email": "st46@test.com",
            "groups": ["普通GPT"],
        })

        # 1) Stale gpt_limit_today=50 + used=4 must NEVER show 'G 剩46' -> must clamp to active free limit 3 (exhausted!)
        today_s = bm.today_str()
        p_stale46["gpt_quota_date"] = today_s
        p_stale46["gpt_used_today"] = 4
        p_stale46["gpt_limit_today"] = 50
        q_st = bm.get_today_gpt_quota(p_stale46, default_limit=3, date_str=today_s)
        assert q_st["state"] == "exhausted" and q_st["limit"] == 3 and q_st["remaining"] == 0, q_st

        # 2) Paid/Pro group quota & golden pill spec
        q_pro0 = bm.get_today_gpt_quota(p_pro, default_limit=3, paid_gpt_groups=["付费Pro"], date_str=today_s)
        assert q_pro0["state"] == "pro_unlimited" and q_pro0["is_pro"] is True and q_pro0["remaining"] is None
        pills_pro0 = QuotaPillsDelegate._build_pill_specs(
            bm.get_today_quota_summary(p_pro, gpt_limit=3, paid_gpt_groups=["付费Pro"], date_str=today_s)
        )
        assert pills_pro0[2]["text"] == "G Pro" and pills_pro0[2]["bg"] == "#B45309" and pills_pro0[2]["fg"] == "#FFFFFF"

        bm.record_gpt_used_today(p_pro, used_count=10, limit=3, date_str=today_s)
        q_pro10 = bm.get_today_gpt_quota(p_pro, default_limit=3, paid_gpt_groups=["付费Pro"], date_str=today_s)
        assert q_pro10["state"] == "pro_unlimited" and q_pro10["used"] == 10
        pills_pro10 = QuotaPillsDelegate._build_pill_specs(
            bm.get_today_quota_summary(p_pro, gpt_limit=3, paid_gpt_groups=["付费Pro"], date_str=today_s)
        )
        assert pills_pro10[2]["text"] == "G Pro·10"

        # 3) Wire BrowserManagerTabWidget <-> GptImageTabWidget via shared mock MainWindow
        ps = PluginServer(port=0)

        class _Sock:
            def __init__(self):
                self.sent = []
            def sendTextMessage(self, s):
                self.sent.append(json.loads(s))
            def peerAddress(self):
                class _A:
                    def toString(self): return "127.0.0.1"
                return _A()

        s_pro, s_n1 = _Sock(), _Sock()
        ps.clients = {
            s_pro: {"client_id": "FC-PRO1@gpt", "instance_id": "FC-PRO1", "email": "pro1@test.com", "platform": "chatgpt", "url": "https://chatgpt.com/", "status": "idle"},
            s_n1: {"client_id": "FC-N001@gpt", "instance_id": "FC-N001", "email": "n1@test.com", "platform": "chatgpt", "url": "https://chatgpt.com/", "status": "idle"},
        }
        mw = type("_MW", (), {"workspace_dir": str(cm.workspace_dir), "browser_manager_model": bm})()
        bm_tab = BrowserManagerTabWidget(bm, ps, mw)
        gpt_tab = GptImageTabWidget(ps, cm, mw)
        mw.browser_manager_tab = bm_tab
        mw.gpt_image_tab = gpt_tab

        try:
            # Compact layout stays well under 1050px
            assert gpt_tab.minimumSizeHint().width() <= 1050, f"Too wide: {gpt_tab.minimumSizeHint().width()}"

            # 4) GptRunSettingsDialog configures Paid/Pro group, pro consecutive fails=5, auto_retry_rounds=1
            sdlg = GptRunSettingsDialog(
                gpt_tab.model.settings,
                browser_groups=bm.groups,
                group_counts={"普通GPT": 3, "付费Pro": 1},
            )
            for i in range(sdlg.list_paid_groups.count()):
                it = sdlg.list_paid_groups.item(i)
                if it.data(Qt.ItemDataRole.UserRole) == "付费Pro":
                    it.setCheckState(Qt.CheckState.Checked)
            sdlg.chk_feedback_quota.setChecked(False)
            sdlg.spin_max_per_acc.setValue(3)
            sdlg.spin_max_consec_fails.setValue(3)
            sdlg.spin_pro_max_consec_fails.setValue(5)
            sdlg.spin_auto_retry_rounds.setValue(1)
            svals = sdlg.values()
            sdlg.close()
            assert svals["paid_gpt_groups"] == ["付费Pro"]
            assert svals["pro_max_consecutive_fails"] == 5
            assert svals["auto_retry_rounds"] == 1
            gpt_tab.model.update_settings(**svals)
            gpt_tab._load_settings_to_ui()
            assert "Pro(1组)" in gpt_tab.lbl_run_params_summary.text()
            assert GptImageModel(cm.workspace_dir).settings["paid_gpt_groups"] == ["付费Pro"]

            # 5) Cooldown clear in BrowserManagerTab MUST completely clear GptImageModel.daily_anomalies + consecutive fails!
            gpt_tab._mark_client_cooldown("FC-N001@gpt", "quota_exceeded", "配额已用完", extra_iid="FC-N001", extra_email="n1@test.com")
            gpt_tab._account_consecutive_fails[f"profile:{p_norm1['id'].lower()}"] = 3
            assert gpt_tab._is_profile_eligible_today(p_norm1, 3) == (False, "cooldown")
            assert bm.get_today_gpt_quota(p_norm1, default_limit=3)["state"] == "cooldown"

            # Simulate BrowserManager right-click "🔓 解除 GPT 18h 冷却"
            bm.clear_gpt_cooldown_only([p_norm1["id"]])
            bm_tab._clear_gpt_model_records_for_profiles([p_norm1["id"]], clear_cooldown=True, clear_usage=False)
            assert bm.get_today_gpt_quota(p_norm1, default_limit=3)["state"] != "cooldown"
            assert gpt_tab.model.get_today_anomaly(gpt_tab._profile_lookup_dict(p_norm1)) is None
            assert gpt_tab._account_consecutive_fails.get(f"profile:{p_norm1['id'].lower()}", 0) == 0
            assert gpt_tab._is_profile_eligible_today(p_norm1, 3) == (True, "")

            # Reverse sync: clearing anomalies in GPT tab ALSO clears BrowserManager cooldown!
            gpt_tab._mark_client_cooldown("FC-N001@gpt", "quota_exceeded", "配额已用完", extra_iid="FC-N001", extra_email="n1@test.com")
            assert bm.get_today_gpt_quota(p_norm1, default_limit=3)["state"] == "cooldown"
            gpt_tab.on_clear_today_anomalies()
            assert bm.get_today_gpt_quota(p_norm1, default_limit=3)["state"] != "cooldown"
            assert gpt_tab._is_profile_eligible_today(p_norm1, 3) == (True, "")

            # 6) Full-capacity wave pool: Pro first (Tier 0), then untested/available normals, skipping stale exhausted!
            clean_p, sk_cd, sk_q, pro_cnt, norm_quota = gpt_tab._collect_eligible_wave_profiles("__ALL__", False, max_per_acc=3)
            assert pro_cnt == 1 and clean_p[0]["id"] == p_pro["id"]
            assert p_norm1["id"] in [p["id"] for p in clean_p] and p_norm2["id"] in [p["id"] for p in clean_p]
            assert p_stale46["id"] not in [p["id"] for p in clean_p]
            assert norm_quota == 6  # p_norm1 (3) + p_norm2 (3)

            # 7) Pro continuous unlimited streaming & 5-consecutive-fail threshold (vs 3 for normal)
            gpt_tab.model.set_output_dir(d / "gpt_out")
            tasks = gpt_tab.model.add_tasks([
                {"project_name": "ProProj", "stage": GPT_STAGE_ASSETS, "name": f"P{i}", "prompt": f"pro prompt {i}"}
                for i in range(1, 13)
            ])
            tids = [t["id"] for t in tasks]

            gpt_tab._wave_active = True
            gpt_tab._wave_scope = "global_all"
            gpt_tab._wave_ready_cids = {"FC-PRO1@gpt"}
            gpt_tab.model.update_settings(stagger_sec=0.0)
            s_pro.sent.clear()
            dispatched1 = gpt_tab.on_start_run(silent=True, restrict_cids={"FC-PRO1@gpt"}, scope="global_all")
            assert dispatched1 == 3  # streaming chunk of 3
            if gpt_tab._prep_worker:
                gpt_tab._prep_worker.wait(5000)
                app.processEvents()
                app.processEvents()
            msgs1 = [m for m in s_pro.sent if m.get("type") == "execute_gpt_tasks"]
            assert len(msgs1) == 1
            assert msgs1[0]["settings"]["max_consecutive_fails"] == 5  # Pro uses 5, NOT 3!
            bid1 = msgs1[0]["batch_id"]
            # Complete all 3 tasks (today_done reaches 3, then 10+3=13) -> Pro MUST immediately receive Chunk 2!
            for pt in msgs1[0]["tasks"]:
                gpt_tab._on_hosted_event({
                    "client_id": "FC-PRO1@gpt",
                    "type": "gpt_task_result",
                    "message": {"batch_id": bid1, "task_id": pt["task_id"], "images": [{"data_url": _data_url_png((10, 80, 140)), "ext": "png"}]},
                })
            s_pro.sent.clear()
            gpt_tab._on_hosted_event({
                "client_id": "FC-PRO1@gpt",
                "type": "gpt_batch_finished",
                "message": {"batch_id": bid1, "done_count": 3, "fail_count": 0, "halted_by_anomaly": False},
            })
            if gpt_tab._prep_worker:
                gpt_tab._prep_worker.wait(5000)
                app.processEvents()
                app.processEvents()
            msgs2 = [m for m in s_pro.sent if m.get("type") == "execute_gpt_tasks"]
            assert len(msgs2) == 1 and len(msgs2[0]["tasks"]) == 3, "Pro must continuously stream Chunk 2 without stopping at 3!"

            # Pro suffers 4 consecutive runtime failures -> STILL NOT cooled down (<5)!
            bid2 = msgs2[0]["batch_id"]
            for k in range(4):
                gpt_tab._on_hosted_event({
                    "client_id": "FC-PRO1@gpt",
                    "type": "gpt_task_status",
                    "message": {
                        "batch_id": bid2,
                        "task_id": tids[3 + k],
                        "status": "failed",
                        "reason": "upload_failed",
                        "hard_stop": False,
                        "error": "参考图上传失败",
                    },
                })
            assert gpt_tab.model.get_account_cooldown("FC-PRO1") is None, "Pro must NOT cooldown at 4/5 consecutive fails"
            # 5th consecutive failure -> NOW Pro enters cooldown!
            gpt_tab._on_hosted_event({
                "client_id": "FC-PRO1@gpt",
                "type": "gpt_task_status",
                "message": {
                    "batch_id": bid2,
                    "task_id": tids[7],
                    "status": "failed",
                    "reason": "timeout",
                    "hard_stop": False,
                    "error": "等待 ChatGPT 出图超时",
                },
            })
            assert gpt_tab.model.get_account_cooldown("FC-PRO1") is not None, "Pro must cooldown at 5/5 consecutive fails"

            # 8) Auto-retry failed tasks after wave pass finishes (default 1 round)
            gpt_tab._is_running = False
            gpt_tab._active_batches.clear()
            # Mark all remaining pending/running as success, and leave 2 explicit failed tasks to verify auto-retry
            for t in gpt_tab.model.tasks:
                if t["status"] in ("pending", "running"):
                    gpt_tab.model.update_task(t["id"], status="success")
            gpt_tab.model.update_task(tids[8], status="failed", message="timeout")
            gpt_tab.model.update_task(tids[9], status="failed", message="已跳过(内容防护): 触发防护限制")
            failed_before = gpt_tab._failed_tasks_for_scope("global_all")
            assert len(failed_before) >= 2

            restarted_passes = []
            gpt_tab._start_wave_pass = lambda profs, pass_label="": (restarted_passes.append((len(profs), pass_label)) or True)
            gpt_tab._wave_cfg = {"group_name": "__ALL__", "only_checked": False, "wave_size": 6, "connect_timeout_sec": 60, "auto_close_wave": True}
            gpt_tab._wave_scope = "global_all"
            gpt_tab._wave_retry_round = 0
            gpt_tab._wave_max_retry_rounds = 1
            gpt_tab._wave_user_stopped = False
            gpt_tab._wave_pending_followup_passes = 0

            gpt_tab._on_wave_all_finished(True, "pass 1 done")
            for _ in range(15):
                app.processEvents()
                time.sleep(0.04)
            assert gpt_tab._wave_retry_round == 1
            assert len(restarted_passes) == 1, f"Expected auto-retry round 1 to launch, got {restarted_passes}"
            assert len(gpt_tab._failed_tasks_for_scope("global_all")) == 0
            assert len(gpt_tab._pending_tasks_for_scope("global_all")) == len(failed_before)
        finally:
            gpt_tab._is_running = False
            gpt_tab._wave_active = False
            gpt_tab._active_batches.clear()
            gpt_tab.cleanup()
            gpt_tab.close()
            bm_tab.cleanup()
            bm_tab.close()
            ps.stop()

    print("PASS - Test 12: v1.6.13 bidirectional cooldown clear, no stale '46', Pro unlimited/5-fail, settings dialog & auto-retry")


def test_13_v1614_guardrail_skip_delete_key_undo_and_between_card_insert_slots(app: QApplication):
    """v1.6.14:
    1) Child/minor guardrail refusal (content_refusal / skip_only) skips ONLY that task, NEVER increments
       consecutive_fails, NEVER cools down/halts the browser (even 5+ times in a row), and keeps wave refill alive.
    2) GptImageReviewDialog Delete key safely archives 1-of-2 duplicate image (keeping task success & good image),
       safely archives redundant standalone image to `已删除/` (removing task so it won't regenerate), ignores Delete
       while typing inside txt_note, and supports instant lossless Undo (`↩️ 撤销删除`).
    3) Between-card `＋` button inserts a `_GptInsertCard` right between Card A and Card B, persists remarks in
       `gpt_review_notes.json["inserts"]`, preserves ordering across reopen, and exports cleanly in both
       `build_review_brief()` and MCP `FlowCueMCPCore.get_gpt_image_review_notes()`.
    """
    from PyQt6.QtCore import QEvent, Qt
    from PyQt6.QtGui import QGuiApplication, QKeyEvent
    from PyQt6.QtWidgets import QMessageBox
    from models.config_manager import ConfigManager
    from models.gpt_image_model import DELETED_ARCHIVE_DIRNAME, GPT_STAGE_KEYFRAMES
    from services.mcp_core import FlowCueMCPCore
    from services.plugin_server import PluginServer
    from views.gpt_image_review_dialog import GptImageReviewDialog, _GptInsertCard, _GptReviewCard
    from views.gpt_image_tab import GptImageTabWidget

    with tempfile.TemporaryDirectory() as tmp:
        d = Path(tmp)
        cm = ConfigManager(d / "ws")
        ps = PluginServer(port=0)

        class _Sock:
            def __init__(self):
                self.sent = []
            def sendTextMessage(self, s):
                self.sent.append(json.loads(s))

        s_g = _Sock()
        ps.clients = {
            s_g: {"client_id": "FC-GRD1@gpt", "instance_id": "FC-GRD1", "email": "grd1@test.com", "platform": "chatgpt", "url": "https://chatgpt.com/", "status": "idle"},
        }
        tab = GptImageTabWidget(ps, cm)
        orig_msg_info = QMessageBox.information
        QMessageBox.information = lambda *a, **k: QMessageBox.StandardButton.Ok
        try:
            root_dir = d / "gpt_root"
            tab.model.set_projects_root_dir(root_dir)
            tab.spin_max_consec_fails.setValue(3)

            # Part A: 5 consecutive child-safety guardrail refusals NEVER stop/cooldown browser!
            p_name = "T0001-LuciaAndSofia"
            tasks = tab.model.add_tasks([
                {"project_name": p_name, "stage": GPT_STAGE_KEYFRAMES, "name": f"B2_SEG01_KF0{i}", "prompt": f"kf {i}"}
                for i in range(1, 7)
            ])
            tids = [t["id"] for t in tasks]
            tab._is_running = True
            tab._active_batches["b_grd"] = {
                "client_id": "FC-GRD1@gpt",
                "account_key": "FC-GRD1",
                "email": "grd1@test.com",
                "task_ids": tids[:5],
            }
            for tid in tids[:5]:
                tab.model.update_task(tid, status="running", assigned_client="FC-GRD1@gpt")

            guardrail_txt = "非常抱歉，生成的图片可能违反了关于青少年与儿童形象适当描绘的防护限制。如果你认为此判断有误，请重试或修改提示语。"
            for tid in tids[:5]:
                tab._on_hosted_event({
                    "client_id": "FC-GRD1@gpt",
                    "type": "gpt_task_status",
                    "message": {
                        "batch_id": "b_grd",
                        "task_id": tid,
                        "status": "failed",
                        "reason": "content_refusal",
                        "hard_stop": False,
                        "skip_only": True,
                        "consecutive_fails": 0,
                        "error": guardrail_txt,
                    },
                })
            assert tab.model.get_account_cooldown("FC-GRD1") is None, "Guardrail refusal MUST NEVER cooldown browser!"
            assert tab._account_consecutive_fails.get("fc-grd1", 0) == 0
            for tid in tids[:5]:
                t_after = tab.model.get_task(tid)
                assert t_after["status"] == "failed" and "已跳过" in (t_after.get("message") or "")
            tab._is_running = False
            tab._active_batches.clear()

            # Part B: Prepare 3 keyframes -> pure numeric 01 (2 variants: 01.png & 01-2.png), 02, 03
            tab.model.delete_tasks(mode="project", project_name=p_name)
            kf_tasks = tab.model.add_tasks([
                {"project_name": p_name, "stage": GPT_STAGE_KEYFRAMES, "name": "B2_SEG01_KF01_Open", "prompt": "open shot"},
                {"project_name": p_name, "stage": GPT_STAGE_KEYFRAMES, "name": "B2_SEG01_KF02_Redundant", "prompt": "redundant shot"},
                {"project_name": p_name, "stage": GPT_STAGE_KEYFRAMES, "name": "B2_SEG01_KF03_React", "prompt": "react shot"},
            ])
            assert [t["output_filename"] for t in kf_tasks] == ["01", "02", "03"]
            kf1_files = tab.model.save_generated_images(kf_tasks[0]["id"], [_data_url_png((20, 80, 140)), _data_url_png((200, 40, 40))])
            kf2_files = tab.model.save_generated_images(kf_tasks[1]["id"], [_data_url_png((120, 120, 20))])
            kf3_files = tab.model.save_generated_images(kf_tasks[2]["id"], [_data_url_png((30, 180, 90))])
            assert [Path(p).name for p in kf1_files] == ["01.png", "01-2.png"]
            assert [Path(p).name for p in kf2_files] == ["02.png"]
            assert [Path(p).name for p in kf3_files] == ["03.png"]

            rev = GptImageReviewDialog(tab.model, initial_project=p_name, initial_stage=GPT_STAGE_KEYFRAMES, parent=tab)
            rev.resize(1120, 720)
            rev.show()
            app.processEvents()
            # 1 任务 = 1 占位：3 个任务严格展示为 3 个占位格（01 含左右双图，02 单图，03 单图）
            assert len(rev._cur_entries) == 3
            assert [e["slot_label"] for e in rev._cur_entries] == ["01", "02", "03"]
            assert len(rev._cur_entries[0]["image_paths"]) == 2
            card0 = rev._cards_by_key[rev._cur_entries[0]["entry_key"]]
            assert len(card0._pair_tiles) == 2

            # B1: Pressing Delete while typing in txt_note MUST NOT delete any image or slot!
            rev._on_card_clicked(rev._cur_entries[0]["entry_key"])
            rev.txt_note.setFocus()
            app.processEvents()
            ev_del = QKeyEvent(QEvent.Type.KeyPress, Qt.Key.Key_Delete, Qt.KeyboardModifier.NoModifier)
            QApplication.sendEvent(rev.txt_note, ev_del)
            app.processEvents()
            assert len(rev._cur_entries[0]["image_paths"]) == 2, "Delete inside txt_note must NOT delete image!"

            # B2: Select variant #2 (01-2.png) inside slot 01 & press Delete -> removes ONLY 01-2.png, keeps 01.png & slot 01 success!
            slot01_key = rev._cur_entries[0]["entry_key"]
            rev._on_variant_selected(slot01_key, 1)
            card0 = rev._cards_by_key[slot01_key]
            card0.setFocus()
            app.processEvents()
            QApplication.sendEvent(card0, QKeyEvent(QEvent.Type.KeyPress, Qt.Key.Key_Delete, Qt.KeyboardModifier.NoModifier))
            app.processEvents()
            assert len(rev._cur_entries) == 3
            assert len(rev._cur_entries[0]["image_paths"]) == 1
            assert not Path(kf1_files[1]).exists(), "Deleted duplicate 01-2.png must move out of stage folder"
            assert Path(kf1_files[0]).is_file(), "Good variant 01.png must stay untouched"
            assert (Path(kf1_files[1]).parent / DELETED_ARCHIVE_DIRNAME / Path(kf1_files[1]).name).is_file()
            t_kf1 = tab.model.get_task(kf_tasks[0]["id"])
            assert t_kf1 is not None and t_kf1["status"] == "success" and len(t_kf1["saved_files"]) == 1

            # B3: Press Delete on single-image slot 02 -> moves 02.png to 已删除/ AND KEEPS empty slot 02 (pending)!
            kf2_key = next(e["entry_key"] for e in rev._cur_entries if e["slot_label"] == "02")
            kf2_card = rev._cards_by_key[kf2_key]
            kf2_card.setFocus()
            rev._selected_key = kf2_key
            app.processEvents()
            QApplication.sendEvent(kf2_card, QKeyEvent(QEvent.Type.KeyPress, Qt.Key.Key_Delete, Qt.KeyboardModifier.NoModifier))
            app.processEvents()
            assert len(rev._cur_entries) == 3, "Deleting image MUST keep empty placeholder slot!"
            e02 = next(e for e in rev._cur_entries if e["slot_label"] == "02")
            assert e02["image_paths"] == []
            assert not Path(kf2_files[0]).exists()
            t_kf2 = tab.model.get_task(kf_tasks[1]["id"])
            assert t_kf2 is not None and t_kf2["status"] == "pending"

            # B4: Undo restores 02.png cleanly, then delete ENTIRE SLOT 02 via delete_selected_slot() -> removes task!
            assert rev.undo_last_delete() is True
            app.processEvents()
            assert Path(kf2_files[0]).is_file()
            assert len(next(e for e in rev._cur_entries if e["slot_label"] == "02")["image_paths"]) == 1
            rev._selected_key = kf2_key
            assert rev.delete_selected_slot() is True
            app.processEvents()
            assert len(rev._cur_entries) == 2
            assert [e["slot_label"] for e in rev._cur_entries] == ["01", "03"]
            assert tab.model.get_task(kf_tasks[1]["id"]) is None, "Deleting slot must remove task"
            assert kf2_files[0] not in tab.model.scan_stage_disk_images(p_name, GPT_STAGE_KEYFRAMES)
            assert rev.btn_undo_delete.isEnabled()

            # Undo whole-slot delete restores task + 02.png, then delete slot 02 again for brief/MCP check
            assert rev.undo_last_delete() is True
            app.processEvents()
            assert len(rev._cur_entries) == 3 and Path(kf2_files[0]).is_file()
            rev._selected_key = next(e["entry_key"] for e in rev._cur_entries if e["slot_label"] == "02")
            assert rev.delete_selected_slot() is True
            app.processEvents()
            assert [e["slot_label"] for e in rev._cur_entries] == ["01", "03"]

            # Part C: Click between-card `＋` on Slot 01 -> inserts `_GptInsertCard` named `01-加` strictly between 01 and 03!
            kf1_key = rev._cur_entries[0]["entry_key"]
            slot0 = rev._slots_by_key[kf1_key]
            slot0.btn_insert_after.click()
            app.processEvents()
            assert len(rev._cur_entries) == 3
            assert [e["slot_label"] for e in rev._cur_entries] == ["01", "01-加", "03"]
            assert rev._cur_entries[1]["kind"] == "insert"
            assert rev._cur_entries[1]["after_name"] == "01"
            assert rev._cur_entries[1]["before_name"] == "03"
            assert len(rev.gal_container.findChildren(_GptInsertCard)) == 1
            assert len(rev.gal_container.findChildren(_GptReviewCard)) == 2

            # Type remark for inserted bridge frame & save
            ins_note = "补插一个女孩转身回头抱紧妹妹的近景过渡镜头，光线与前帧一致"
            rev.txt_note.setPlainText(ins_note)
            rev.save_current_note()
            app.processEvents()
            rev.on_copy_current_brief()
            cb_text = QGuiApplication.clipboard().text()
            assert "补插" in cb_text and ins_note in cb_text
            assert "01-加" in cb_text and "`01`" in cb_text and "`03`" in cb_text
            assert "`02`" in cb_text
            rev.close()

            # Re-open review dialog -> inserted slot `01-加` stays in exact position [01, 01-加, 03] with remark preserved!
            rev2 = GptImageReviewDialog(tab.model, initial_project=p_name, initial_stage=GPT_STAGE_KEYFRAMES, parent=tab)
            assert [e.get("kind") for e in rev2._cur_entries] == ["task", "insert", "task"]
            assert [e.get("slot_label") for e in rev2._cur_entries] == ["01", "01-加", "03"]
            assert rev2._cur_entries[1]["review_note"] == ins_note

            # Verify MCP flowcue_get_gpt_image_review_notes exposes inserts (`01-加`) + deleted + brief!
            mcp_core = FlowCueMCPCore(cm.workspace_dir, notify_ui=False)
            mcp_notes = mcp_core.get_gpt_image_review_notes(project_name=p_name, stage=GPT_STAGE_KEYFRAMES)
            assert mcp_notes["ok"] is True
            assert mcp_notes["insert_count"] == 1
            assert mcp_notes["deleted_count"] == 1
            assert mcp_notes["count"] == 1
            assert len(mcp_notes["inserts"]) == 1
            assert mcp_notes["inserts"][0]["slot_name"] == "01-加"
            assert mcp_notes["inserts"][0]["note"] == ins_note
            assert mcp_notes["inserts"][0]["after_image_path"] == kf1_files[0]
            assert mcp_notes["inserts"][0]["before_image_path"] == kf3_files[0]
            assert ins_note in mcp_notes["ai_rework_brief"]

            # Delete inserted card via Delete key + Undo restores it!
            ins_key = rev2._cur_entries[1]["entry_key"]
            rev2._selected_key = ins_key
            assert rev2.delete_selected_entry() is True
            assert len(rev2._cur_entries) == 2
            assert rev2.undo_last_delete() is True
            assert len(rev2._cur_entries) == 3 and rev2._cur_entries[1]["kind"] == "insert"
            rev2.close()
        finally:
            QMessageBox.information = orig_msg_info
            tab.cleanup()
            tab.close()
            ps.stop()

    print("PASS - Test 13: v1.6.14 guardrail skip-only, Delete key + undo, between-card + insert slots & MCP export")


def test_14_v1615_unified_stop_button_for_global_and_wave_mode(app: QApplication):
    """v1.6.15: 同一「⏹ 停止」按钮统一支持随时停止「🚀 全局开始」与「🌐 分批启停」（含开窗等待/波间切换/运行中强制收回任务）。"""
    from models.browser_manager_model import BrowserManagerModel
    from models.config_manager import ConfigManager
    from models.gpt_image_model import GPT_STAGE_ASSETS
    from services.plugin_server import PluginServer
    from views.browser_manager_tab import BrowserManagerTabWidget
    from views.gpt_image_tab import GptImageTabWidget

    with tempfile.TemporaryDirectory() as tmp:
        d = Path(tmp)
        cm = ConfigManager(d / "ws")
        bm = BrowserManagerModel(cm.workspace_dir)
        p1 = bm.add_profile({
            "browser_kind": "brave",
            "exe_path": r"C:\Fake\brave.exe",
            "user_data_dir": r"C:\Fake\UD",
            "profile_dir": "Profile 1",
            "display_name": "分身1",
            "instance_id": "FC-STP1",
            "email": "s1@test.com",
        })
        ps = PluginServer(port=0)

        class _Sock:
            def __init__(self):
                self.sent = []
            def sendTextMessage(self, s):
                self.sent.append(json.loads(s))

        s1 = _Sock()
        ps.clients = {
            s1: {"client_id": "FC-STP1@gpt", "instance_id": "FC-STP1", "email": "s1@test.com", "platform": "chatgpt", "url": "https://chatgpt.com/", "status": "idle"},
        }
        mw = type("_MW", (), {"workspace_dir": str(cm.workspace_dir), "browser_manager_model": bm})()
        bm_tab = BrowserManagerTabWidget(bm, ps, mw)
        tab = GptImageTabWidget(ps, cm, mw)
        mw.browser_manager_tab = bm_tab
        mw.gpt_image_tab = tab

        try:
            # 1) Initial idle state
            assert tab.btn_start.isEnabled() is True
            assert tab.btn_wave.isEnabled() is True
            assert tab.btn_stop.isEnabled() is False

            # 2) Wave Mode starts (before any browser even connects) -> btn_stop IMMEDIATELY enabled!
            tasks = tab.model.add_tasks([
                {"project_name": "P_Stop", "stage": GPT_STAGE_ASSETS, "name": "S1", "prompt": "p1"},
                {"project_name": "P_Stop", "stage": GPT_STAGE_ASSETS, "name": "S2", "prompt": "p2"},
            ])
            sched_events = []

            class _MockWaveSched:
                def __init__(self):
                    self.active = False
                def start(self, *a, **k):
                    self.active = True
                    sched_events.append("start")
                    return True
                def stop(self):
                    self.active = False
                    sched_events.append("stop")
                def is_active(self):
                    return self.active
                def notify_wave_tasks_done(self, stop_after_close=False):
                    sched_events.append(("done", stop_after_close))

            mock_sched = _MockWaveSched()
            tab._wave_scheduler = mock_sched
            tab._wave_user_stopped = False
            tab._wave_cfg = {"wave_size": 2, "connect_timeout_sec": 60, "auto_close_wave": True}
            tab._wave_scope = "global_all"

            assert tab._start_wave_pass([p1], pass_label="start wave") is True
            assert tab._wave_active is True
            assert tab.btn_stop.isEnabled() is True, "Stop button MUST be enabled as soon as Wave Mode starts!"
            assert "停止分批" in tab.btn_stop.text()
            assert tab.btn_start.isEnabled() is False
            assert tab.btn_wave.isEnabled() is False

            # 3) Between waves: _finish_gpt_run() finishes wave 1 batch while _wave_active is still True -> btn_stop STAYS enabled!
            tab._is_running = True
            tab._finish_gpt_run()
            assert tab._wave_active is True
            assert tab.btn_stop.isEnabled() is True, "Stop button MUST remain enabled between waves!"
            assert tab.btn_start.isEnabled() is False
            assert tab.btn_wave.isEnabled() is False

            # 4) Active batch + wave running -> clicking btn_stop IMMEDIATELY stops BOTH wave & active tasks and reverts running -> pending!
            tab._is_running = True
            tab._active_batches["b_stop1"] = {
                "client_id": "FC-STP1@gpt",
                "account_key": "FC-STP1",
                "email": "s1@test.com",
                "task_ids": [tasks[0]["id"]],
            }
            tab.model.update_task(tasks[0]["id"], status="running", assigned_client="FC-STP1@gpt")
            s1.sent.clear()

            tab.btn_stop.click()
            app.processEvents()
            assert tab._wave_active is False
            assert tab._is_running is False
            assert tab._wave_user_stopped is True
            assert "stop" in sched_events
            assert not tab._active_batches
            assert tab.model.get_task(tasks[0]["id"])["status"] == "pending", "Running task must revert to pending on stop!"
            assert any(m.get("action") == "stop_gpt_tasks" or m.get("type") == "stop_gpt_tasks" for m in s1.sent)
            assert tab.btn_start.isEnabled() is True
            assert tab.btn_wave.isEnabled() is True
            assert tab.btn_stop.isEnabled() is False
            assert tab.btn_stop.text() == "⏹ 停止"

            # Stale queued retry/follow-up pass MUST be ignored after user stopped wave!
            assert tab._start_wave_pass([p1], pass_label="stale retry") is False
            assert tab._wave_active is False

            # 5) Global Start mode -> btn_stop enabled -> click stops cleanly!
            tab.model.update_settings(stagger_sec=0.0)
            cnt = tab.on_start_run(silent=True, scope="global_all")
            assert cnt > 0
            assert tab.btn_stop.isEnabled() is True
            assert tab.btn_wave.isEnabled() is False
            assert tab.btn_start.isEnabled() is False
            if tab._prep_worker:
                tab._prep_worker.wait(5000)
                app.processEvents()
            tab.btn_stop.click()
            app.processEvents()
            assert tab._is_running is False
            assert tab.btn_start.isEnabled() is True
            assert tab.btn_wave.isEnabled() is True
            assert tab.btn_stop.isEnabled() is False
        finally:
            tab._is_running = False
            tab._wave_active = False
            tab._active_batches.clear()
            tab.cleanup()
            tab.close()
            bm_tab.cleanup()
            bm_tab.close()
            ps.stop()

    print("PASS - Test 14: v1.6.15 unified Stop button for both Global & Wave modes + clean task recovery")


def test_15_v1616_numeric_keyframes_slots_carousel_and_completed_archive(app: QApplication):
    """v1.6.16:
    1) Keyframes strictly save as pure sequential numbers (01, 02, 03, 04, 05) and multi-image saves as 05.png + 05-2.png + 05-3.png.
    2) Same-slot gallery renders: 0 images -> empty slot, 2 images -> side-by-side pair, 3+ images -> carousel + ⭐ keep-only + Undo.
    3) Inserting between 04 and 05 auto-names `04-加` (then `04-加2`), sorts strictly 01..04, 04-加, 04-加2, 05; generating real `04-加.png` auto-merges cleanly!
    4) Both GPT Image and Story Video ignore `已完成/` directories during scanning, release QFileSystemWatcher/QMediaPlayer locks before moving, and archive selected/checked projects into `<root>/已完成/` without WinError 32.
    """
    from PyQt6.QtCore import Qt
    from models.config_manager import ConfigManager
    from models.gpt_image_model import COMPLETED_ARCHIVE_DIRNAME, GPT_STAGE_ASSETS, GPT_STAGE_KEYFRAMES
    from models.story_project_model import scan_story_root
    from services.plugin_server import PluginServer
    from views.gpt_image_review_dialog import GptImageReviewDialog
    from views.gpt_image_tab import GptImageTabWidget
    from views.story_video_tab import StoryVideoTabWidget

    with tempfile.TemporaryDirectory() as tmp:
        d = Path(tmp)
        cm = ConfigManager(d / "ws")
        ps = PluginServer(port=0)
        gpt_root = d / "gpt_root"
        story_root = d / "story_root"

        # Pre-create an already-existing `已完成` folder in BOTH roots with archived projects inside -> MUST NEVER be scanned!
        (gpt_root / COMPLETED_ARCHIVE_DIRNAME / "OldDoneGptProj" / "03_剧情关键帧_Batch2").mkdir(parents=True, exist_ok=True)
        (story_root / COMPLETED_ARCHIVE_DIRNAME / "00_OldDoneStory" / "SEG01_10s").mkdir(parents=True, exist_ok=True)
        (story_root / COMPLETED_ARCHIVE_DIRNAME / "00_OldDoneStory" / "SEG01_10s" / "p.txt").write_text("old", encoding="utf-8")

        # Create 2 active story projects
        sp1 = story_root / "01_StoryAlpha"
        seg1 = sp1 / "EP01_SEG01_10s_Intro"
        seg1.mkdir(parents=True, exist_ok=True)
        (seg1 / "EP01_SEG01_10s_Intro.txt").write_text("Prompt @image1", encoding="utf-8")
        (seg1 / "@image1_a.png").write_bytes(base64.b64decode(_data_url_png().split(",", 1)[1]))

        sp2 = story_root / "02_StoryBeta"
        seg2 = sp2 / "EP01_SEG01_10s_Intro"
        seg2.mkdir(parents=True, exist_ok=True)
        (seg2 / "EP01_SEG01_10s_Intro.txt").write_text("Prompt beta @image1", encoding="utf-8")
        (seg2 / "@image1_b.png").write_bytes(base64.b64decode(_data_url_png().split(",", 1)[1]))

        cm.story_root_dir = str(story_root)
        cm.save()

        mw = type("_MW16", (), {"workspace_dir": str(cm.workspace_dir)})()
        story_tab = StoryVideoTabWidget(ps, cm, mw)
        gpt_tab = GptImageTabWidget(ps, cm, mw)
        mw.story_video_tab = story_tab
        mw.gpt_image_tab = gpt_tab

        try:
            gpt_tab.model.set_projects_root_dir(gpt_root)
            assert COMPLETED_ARCHIVE_DIRNAME not in gpt_tab.model.discover_project_names()

            # 1) Add 5 keyframes with noisy AI names -> auto-named 01..05
            proj_a = "P01_ChurchMiracle"
            proj_b = "P02_BreadMiracle"
            kfs = gpt_tab.model.add_tasks([
                {"project_name": proj_a, "stage": GPT_STAGE_KEYFRAMES, "name": f"B2_SEG0{i}_ComplexEnglishName_{i}", "prompt": f"frame {i}"}
                for i in range(1, 6)
            ])
            gpt_tab.model.add_tasks([
                {"project_name": proj_b, "stage": GPT_STAGE_ASSETS, "name": "C1_Hero_1x4", "prompt": "hero sheet"},
            ])
            assert [t["output_filename"] for t in kfs] == ["01", "02", "03", "04", "05"]

            # Save: 01 = empty (0 imgs), 02 = 1 img, 03 = 3 imgs (carousel), 04 = 1 img, 05 = 2 imgs (side-by-side)
            f02 = gpt_tab.model.save_generated_images(kfs[1]["id"], [_data_url_png((20, 40, 200))])
            f03 = gpt_tab.model.save_generated_images(kfs[2]["id"], [_data_url_png((10, 120, 20)), _data_url_png((200, 100, 10)), _data_url_png((180, 20, 180))])
            f04 = gpt_tab.model.save_generated_images(kfs[3]["id"], [_data_url_png((40, 160, 160))])
            f05 = gpt_tab.model.save_generated_images(kfs[4]["id"], [_data_url_png((200, 30, 30)), _data_url_png((30, 30, 200))])
            assert [Path(x).name for x in f02] == ["02.png"]
            assert [Path(x).name for x in f03] == ["03.png", "03-2.png", "03-3.png"]
            assert [Path(x).name for x in f04] == ["04.png"]
            assert [Path(x).name for x in f05] == ["05.png", "05-2.png"]

            # 2) Open Review Dialog -> strictly 5 slots in exact order 01..05
            rev = GptImageReviewDialog(gpt_tab.model, initial_project=proj_a, initial_stage=GPT_STAGE_KEYFRAMES, parent=gpt_tab)
            rev.resize(1160, 740)
            rev.show()
            app.processEvents()
            assert [e["slot_label"] for e in rev._cur_entries] == ["01", "02", "03", "04", "05"]
            assert rev._cur_entries[0]["image_paths"] == []  # 01 empty
            assert len(rev._cur_entries[2]["image_paths"]) == 3  # 03 carousel
            assert len(rev._cur_entries[4]["image_paths"]) == 2  # 05 pair

            c05 = rev._cards_by_key[rev._cur_entries[4]["entry_key"]]
            assert len(c05._pair_tiles) == 2, "2-image slot MUST render 2 side-by-side tiles!"

            # Carousel on 03: cycle to index 1 (03-2.png), then ⭐ keep-only -> keeps 03-2.png & removes 03.png + 03-3.png!
            k03 = rev._cur_entries[2]["entry_key"]
            c03 = rev._cards_by_key[k03]
            c03._cycle_variant(1)
            app.processEvents()
            assert rev._cur_entries[2]["active_image_idx"] == 1
            assert Path(rev._cur_entries[2]["image_path"]).name == "03-2.png"
            rev._selected_key = k03
            assert rev.keep_only_selected_variant() is True
            app.processEvents()
            assert [Path(x).name for x in rev._cur_entries[2]["image_paths"]] == ["03-2.png"]
            assert not Path(f03[0]).exists() and not Path(f03[2]).exists() and Path(f03[1]).is_file()

            # Undo keep-only restores ALL 3 files of 03 cleanly!
            assert rev.undo_last_delete() is True
            app.processEvents()
            assert [Path(x).name for x in rev._cur_entries[2]["image_paths"]] == ["03.png", "03-2.png", "03-3.png"]

            # 3) Insert between 04 and 05 twice -> `04-加` and `04-加2` sorted strictly between 04 and 05!
            k04 = rev._cur_entries[3]["entry_key"]
            ins1 = rev.insert_slot_after_entry(k04)
            assert ins1["slot_name"] == "04-加"
            ins2 = rev.insert_slot_after_entry(k04)
            assert ins2["slot_name"] == "04-加2"
            assert [e["slot_label"] for e in rev._cur_entries] == ["01", "02", "03", "04", "04-加", "04-加2", "05"]

            # Add real task for `04-加` & generate 2 images -> `04-加.png` + `04-加-2.png`, auto-dedupes insert placeholder!
            t_add = gpt_tab.model.add_tasks([
                {"project_name": proj_a, "stage": GPT_STAGE_KEYFRAMES, "name": "04-加", "output_filename": "04-加", "prompt": "bridge close-up"},
            ])[0]
            assert t_add["output_filename"] == "04-加"
            f_add = gpt_tab.model.save_generated_images(t_add["id"], [_data_url_png((99, 99, 99)), _data_url_png((11, 22, 33))])
            assert [Path(x).name for x in f_add] == ["04-加.png", "04-加-2.png"]
            rev.reload_all(preferred_project=proj_a)
            assert [e["slot_label"] for e in rev._cur_entries] == ["01", "02", "03", "04", "04-加", "04-加2", "05"]
            e_add = next(e for e in rev._cur_entries if e["slot_label"] == "04-加")
            assert e_add["kind"] == "task" and len(e_add["image_paths"]) == 2
            rev.close()

            # 4) Story Video scanning MUST ignore `已完成/`, and archiving active watched project MUST succeed with 0 lock errors!
            assert [p["name"] for p in scan_story_root(story_root)] == ["01_StoryAlpha", "02_StoryBeta"]
            story_tab.reload_story_projects()
            assert [p["name"] for p in story_tab.projects] == ["01_StoryAlpha", "02_StoryBeta"]
            # Currently selected project is 01_StoryAlpha AND watched by QFileSystemWatcher!
            assert story_tab.current_project["name"] == "01_StoryAlpha"
            assert str(sp1.resolve()) in set(story_tab._fs_watcher.directories())
            assert str(sp2.resolve()) not in set(story_tab._fs_watcher.directories()), "Unselected projects should NOT hold Windows watcher handles!"

            res_story_arch = story_tab.archive_projects_to_completed([story_tab.current_project], silent=True)
            assert res_story_arch["ok"] is True and len(res_story_arch["moved"]) == 1
            assert not sp1.exists()
            assert (story_root / COMPLETED_ARCHIVE_DIRNAME / "01_StoryAlpha" / "EP01_SEG01_10s_Intro" / "@image1_a.png").is_file()
            assert [p["name"] for p in story_tab.projects] == ["02_StoryBeta"]

            # 5) GPT Image archiving moves checked/selected projects to `<gpt_root>/已完成/`, cleans tasks & hides from list!
            res_gpt_arch = gpt_tab.archive_projects_to_completed([proj_a, proj_b], silent=True)
            assert res_gpt_arch["ok"] is True and len(res_gpt_arch["moved"]) == 2
            assert not (gpt_root / proj_a).exists() and not (gpt_root / proj_b).exists()
            assert (gpt_root / COMPLETED_ARCHIVE_DIRNAME / proj_a / "03_剧情关键帧_Batch2" / "05.png").is_file()
            assert (gpt_root / COMPLETED_ARCHIVE_DIRNAME / proj_a / "03_剧情关键帧_Batch2" / "04-加.png").is_file()
            assert gpt_tab.model.discover_project_names() == []
            assert len(gpt_tab.model.tasks) == 0
        finally:
            gpt_tab.cleanup()
            gpt_tab.close()
            story_tab.cleanup()
            story_tab.close()
            ps.stop()

    print("PASS - Test 15: v1.6.16 numeric 01..05 & 04-加 keyframes, 1-slot gallery (empty/pair/carousel), and lock-free 已完成 archive")


def test_16_project_general_review_note(app: QApplication):
    """大任务整体总备注（整体剧情/全局修改）全链路验证：
    1) 模型持久化至 gpt_review_notes.json (`project_note`)，与单图备注/补插互不覆盖；
    2) build_review_brief 与 MCP get_gpt_image_review_notes 置顶透出总备注（仅总备注时也能导出）；
    3) GptImageReviewDialog：左侧总备注编辑、焦点在总备注框按 Delete 不误删图、切换项目/点关闭自动保存、清空、仅看有返修大任务联动；
    4) GptImageTabWidget：左侧大任务列表显示 🌐总备注 徽标与 Tooltip，且「待返修」筛选包含仅填总备注的大任务。
    """
    from unittest.mock import patch
    from PyQt6.QtCore import Qt
    from PyQt6.QtGui import QKeyEvent
    from PyQt6.QtWidgets import QMessageBox
    from models.config_manager import ConfigManager
    from models.gpt_image_model import GPT_STAGE_KEYFRAMES
    from services.mcp_core import FlowCueMCPCore
    from services.plugin_server import PluginServer
    from views.gpt_image_review_dialog import GptImageReviewDialog
    from views.gpt_image_tab import GptImageTabWidget

    with tempfile.TemporaryDirectory() as tmp:
        d = Path(tmp)
        cm = ConfigManager(d / "ws")
        ps = PluginServer(port=0)
        gpt_root = d / "gpt_root"
        mw = type("_MW17", (), {"workspace_dir": str(cm.workspace_dir)})()
        tab = GptImageTabWidget(ps, cm, mw)

        try:
            tab.model.set_projects_root_dir(gpt_root)
            p_edit = "P01_PlotRewrite"
            p_clean = "P02_CleanProject"
            t1 = tab.model.add_tasks([
                {"project_name": p_edit, "stage": GPT_STAGE_KEYFRAMES, "name": "kf1", "prompt": "scene 1"},
                {"project_name": p_edit, "stage": GPT_STAGE_KEYFRAMES, "name": "kf2", "prompt": "scene 2"},
            ])
            t2 = tab.model.add_tasks([
                {"project_name": p_clean, "stage": GPT_STAGE_KEYFRAMES, "name": "kf1", "prompt": "clean scene"},
            ])
            tab.model.save_generated_images(t1[0]["id"], [_data_url_png((30, 80, 180))])
            tab.model.save_generated_images(t1[1]["id"], [_data_url_png((80, 150, 60))])
            tab.model.save_generated_images(t2[0]["id"], [_data_url_png((180, 60, 40))])

            # 1) Set general project note ONLY (no single-image note, no inserts)
            note_v1 = "整体剧情修改：后半段改成女主主动归还面包并发现暗线信物，全片统一暖调。"
            res_set = tab.model.set_project_review_note(p_edit, note_v1)
            assert res_set["project_note"] == note_v1 and res_set["has_project_note"] is True
            assert tab.model.get_project_review_note(p_edit) == note_v1

            # Verify JSON on disk & summary flags
            notes_json = json.loads((gpt_root / p_edit / "gpt_review_notes.json").read_text(encoding="utf-8"))
            assert notes_json["project_note"] == note_v1
            sums = {s["project_name"]: s for s in tab.model.list_projects_summary()}
            assert sums[p_edit]["has_project_note"] is True
            assert sums[p_edit]["project_note"] == note_v1
            assert sums[p_edit]["is_completed"] is False
            assert sums[p_clean]["has_project_note"] is False
            assert sums[p_clean]["is_completed"] is True

            # 2) Brief + MCP with ONLY general project note
            brief_only = tab.model.build_review_brief(project_name=p_edit, stage=GPT_STAGE_KEYFRAMES)
            assert brief_only["count"] == 1
            assert brief_only["project_note_count"] == 1
            assert brief_only["rework_count"] == 0
            assert brief_only["insert_count"] == 0
            assert brief_only["projects_count"] == 1
            assert "本大任务总备注" in brief_only["ai_rework_brief"]
            assert note_v1 in brief_only["ai_rework_brief"]

            mcp_core = FlowCueMCPCore(cm.workspace_dir, notify_ui=False)
            mcp_only = mcp_core.get_gpt_image_review_notes(project_name=p_edit, stage=GPT_STAGE_KEYFRAMES)
            assert mcp_only["ok"] is True
            assert mcp_only["count"] == 1
            assert mcp_only["project_note_count"] == 1
            assert len(mcp_only["project_notes"]) == 1
            assert mcp_only["project_notes"][0]["note"] == note_v1
            assert note_v1 in mcp_only["ai_rework_brief"]

            # Add single-image note + insert slot -> MUST preserve project_note and place it FIRST in brief!
            tab.model.set_task_review(t1[0]["id"], review_note="第1帧表情不够委屈")
            tab.model.add_review_insert_slot(p_edit, GPT_STAGE_KEYFRAMES, after_name="01", before_name="02", note="加一个特写过渡")
            assert tab.model.get_project_review_note(p_edit) == note_v1, "Single-image & insert edits must NOT clobber project_note!"

            brief_combo = tab.model.build_review_brief(project_name=p_edit, stage=GPT_STAGE_KEYFRAMES)
            assert brief_combo["count"] == 3
            assert brief_combo["project_note_count"] == 1
            assert brief_combo["rework_count"] == 1
            assert brief_combo["insert_count"] == 1
            txt = brief_combo["ai_rework_brief"]
            pos_pnote = txt.index("本大任务总备注")
            pos_rework = txt.index("需返修的现有图片")
            pos_insert = txt.index("需在图间补插的新占位")
            assert pos_pnote < pos_rework < pos_insert, "Project general note MUST appear first before per-image items & inserts!"

            # Clear per-image note & insert so p_edit has ONLY project_note for UI filter verification
            tab.model.set_task_review(t1[0]["id"], review_status="pending", review_note="")
            for ins in tab.model.list_review_inserts(p_edit):
                tab.model.delete_review_insert_slot(p_edit, ins["insert_id"])
            assert tab.model.get_project_review_note(p_edit) == note_v1

            # 3) Main tab badge + "rework" filter includes project with ONLY project_note
            tab.refresh_projects_list(force_story_refresh=True)
            app.processEvents()
            items_txt = [tab.list_projects.item(i).text() for i in range(tab.list_projects.count())]
            p_edit_item_txt = next(t for t in items_txt if p_edit in t)
            assert "🌐总备注" in p_edit_item_txt
            tab._project_filter = "rework"
            tab.refresh_projects_list(force_story_refresh=False)
            app.processEvents()
            rework_names = [tab.list_projects.item(i).data(Qt.ItemDataRole.UserRole) for i in range(tab.list_projects.count())]
            assert p_edit in rework_names and p_clean not in rework_names

            # 4) Review dialog UI: load, Delete-key focus safety, auto-flush on switch & accept(), filter, clear
            dlg = GptImageReviewDialog(tab.model, initial_project=p_edit, initial_stage=GPT_STAGE_KEYFRAMES, parent=tab)
            dlg.resize(1160, 740)
            dlg.show()
            app.processEvents()

            assert dlg.txt_project_note.toPlainText().strip() == note_v1
            assert "🌐总备注" in dlg.lbl_summary.text()
            assert "总备注" in dlg.btn_copy_all.text()

            # Focus inside txt_project_note + press Delete -> MUST NOT delete selected gallery image!
            dlg.txt_project_note.setFocus()
            app.processEvents()
            before_files = list(tab.model.find_task_existing_files(t1[0]))
            dlg.keyPressEvent(QKeyEvent(QKeyEvent.Type.KeyPress, Qt.Key.Key_Delete, Qt.KeyboardModifier.NoModifier))
            app.processEvents()
            assert list(tab.model.find_task_existing_files(t1[0])) == before_files, "Delete inside txt_project_note must NOT delete card image!"

            # Filter "仅看有返修大任务" keeps p_edit (which has ONLY project_note) and hides p_clean
            dlg.chk_only_rework_proj.setChecked(True)
            app.processEvents()
            shown_projs = [dlg.list_projects.item(i).data(Qt.ItemDataRole.UserRole) for i in range(dlg.list_projects.count())]
            assert shown_projs == [p_edit]
            dlg.chk_only_rework_proj.setChecked(False)
            app.processEvents()

            # Edit p_edit general note WITHOUT clicking Save, then switch to p_clean -> auto-flushes p_edit!
            note_v2 = "整体剧情二改：把结局改成温暖团圆，并删掉所有雨夜戏。"
            dlg.txt_project_note.setPlainText(note_v2)
            assert dlg._project_note_dirty is True
            clean_row = next(
                i for i in range(dlg.list_projects.count())
                if dlg.list_projects.item(i).data(Qt.ItemDataRole.UserRole) == p_clean
            )
            dlg.list_projects.setCurrentRow(clean_row)
            app.processEvents()
            assert tab.model.get_project_review_note(p_edit) == note_v2, "Switching project MUST auto-save dirty project note!"
            assert dlg._cur_project == p_clean
            assert dlg.txt_project_note.toPlainText().strip() == ""

            # Type note in p_clean and click Copy Current Brief (mock QMessageBox) -> auto-flushes & copies!
            clean_note = "整体节奏加快，前 3 帧全部改为近景特写。"
            dlg.txt_project_note.setPlainText(clean_note)
            with patch.object(QMessageBox, "information"):
                dlg.on_copy_current_brief()
            assert tab.model.get_project_review_note(p_clean) == clean_note

            # Edit p_clean again and close via accept() -> done() MUST auto-flush!
            clean_note_v2 = "整体节奏加快，最后补一个微笑定格。"
            dlg.txt_project_note.setPlainText(clean_note_v2)
            assert dlg._project_note_dirty is True
            dlg.accept()
            app.processEvents()
            assert tab.model.get_project_review_note(p_clean) == clean_note_v2, "Dialog accept() MUST auto-flush dirty project note!"

            # Re-open dialog and clear p_clean note -> clears JSON & removes badge
            dlg2 = GptImageReviewDialog(tab.model, initial_project=p_clean, initial_stage=GPT_STAGE_KEYFRAMES, parent=tab)
            dlg2.show()
            app.processEvents()
            assert dlg2.txt_project_note.toPlainText().strip() == clean_note_v2
            dlg2.clear_current_project_note()
            app.processEvents()
            assert tab.model.get_project_review_note(p_clean) == ""
            assert dlg2.txt_project_note.toPlainText().strip() == ""
            dlg2.close()
        finally:
            tab.cleanup()
            tab.close()
            ps.stop()

    print("PASS - Test 16: Project-level general review note (persistence, brief/MCP priority, auto-flush UI & filters)")


def test_17_gpt_webp_auto_converted_to_true_png():
    """WEBP images returned by ChatGPT (even with fake data:image/png header) are losslessly converted to genuine PNG."""
    import base64
    from io import BytesIO
    from PIL import Image
    from models.gpt_image_model import GPT_STAGE_ASSETS, GPT_STAGE_KEYFRAMES
    from services.gpt_image_collage import ensure_png_if_webp, guess_image_ext

    def _make_webp_data_url(color_rgba, mime="image/webp"):
        buf = BytesIO()
        Image.new("RGBA", (24, 16), color_rgba).save(buf, format="WEBP", lossless=True)
        raw = buf.getvalue()
        assert raw[:4] == b"RIFF" and raw[8:12] == b"WEBP", "Test fixture must be genuine WEBP bytes!"
        return f"data:{mime};base64,{base64.b64encode(raw).decode('ascii')}"

    def _make_jpeg_data_url(color_rgb):
        buf = BytesIO()
        Image.new("RGB", (20, 20), color_rgb).save(buf, format="JPEG")
        return f"data:image/jpeg;base64,{base64.b64encode(buf.getvalue()).decode('ascii')}"

    # Direct helper check: WEBP -> genuine PNG
    webp_raw_b64 = _make_webp_data_url((10, 120, 220, 200)).split(",", 1)[1]
    png_bytes, ext, converted = ensure_png_if_webp(base64.b64decode(webp_raw_b64))
    assert converted is True and ext == ".png"
    assert png_bytes[:8] == b"\x89PNG\r\n\x1a\n"
    assert guess_image_ext(png_bytes) == ".png"

    with tempfile.TemporaryDirectory() as tmp:
        ws = Path(tmp) / "ws"
        root = Path(tmp) / "gpt_root"
        ws.mkdir(parents=True)
        root.mkdir(parents=True)
        m = GptImageModel(ws)
        m.set_projects_root_dir(root)

        # 1) Keyframe task receives 1 genuine WEBP + 1 WEBP disguised as data:image/png
        kf_task = m.add_tasks([{
            "name": "01_雨夜开场",
            "prompt": "test",
            "project_name": "01_WEBP转PNG测试",
            "stage": GPT_STAGE_KEYFRAMES,
        }])[0]
        saved_kf = m.save_generated_images(
            kf_task["id"],
            [
                _make_webp_data_url((255, 40, 80, 255), mime="image/webp"),
                _make_webp_data_url((40, 200, 100, 180), mime="image/png"),  # fake MIME, real WEBP magic bytes!
            ],
        )
        assert len(saved_kf) == 2
        for fp_str in saved_kf:
            fp = Path(fp_str)
            assert fp.suffix.lower() == ".png", f"Expected .png, got {fp.name}"
            raw_on_disk = fp.read_bytes()
            assert raw_on_disk[:8] == b"\x89PNG\r\n\x1a\n", f"{fp.name} must have genuine PNG magic header!"
            with Image.open(fp) as im:
                assert im.format == "PNG" and im.size == (24, 16)
        assert Path(saved_kf[0]).name == "01.png"
        assert Path(saved_kf[1]).name == "01-2.png"
        kf_after = m.get_task(kf_task["id"])
        assert kf_after["last_webp_converted_count"] == 2
        assert "WEBP 转为 PNG" in kf_after["message"]

        # 2) Asset task receives WEBP -> saved as true PNG
        asset_task = m.add_tasks([{
            "name": "C1_主角四视图",
            "prompt": "asset test",
            "project_name": "01_WEBP转PNG测试",
            "stage": GPT_STAGE_ASSETS,
        }])[0]
        saved_asset = m.save_generated_images(asset_task["id"], [_make_webp_data_url((12, 34, 56, 255))])
        assert Path(saved_asset[0]).name == "C1_主角四视图.png"
        assert Path(saved_asset[0]).read_bytes()[:8] == b"\x89PNG\r\n\x1a\n"

        # 3) Native PNG & JPEG pass through cleanly with last_webp_converted_count == 0
        ok_task = m.add_tasks([{
            "name": "02_原生格式",
            "prompt": "native",
            "project_name": "01_WEBP转PNG测试",
            "stage": GPT_STAGE_KEYFRAMES,
        }])[0]
        saved_ok = m.save_generated_images(ok_task["id"], [_data_url_png((90, 90, 90)), _make_jpeg_data_url((10, 20, 30))])
        assert Path(saved_ok[0]).suffix == ".png" and Path(saved_ok[1]).suffix == ".jpg"
        assert m.get_task(ok_task["id"])["last_webp_converted_count"] == 0

    print("PASS - Test 17: GPT WEBP (including fake PNG MIME) auto-converted losslessly to genuine PNG")


def test_18_gpt_zero_image_cooldown_and_not_logged_in_skip_and_tagging(app: QApplication):
    """v1.6.17:
    1) Rolling 24h 0-image quota tooltip ('11:13 前还可生成 0 张图像') with explicit cooldown_until / reset_time
       immediately stops & cools ONLY that browser until the exact reset time (not midnight, not hardcoded 18h),
       syncs exact expires_ts to BrowserManagerModel, and requeues the task back to pending for healthy siblings!
    2) ChatGPT logged_in=False clients NEVER stall _wave_page_ready_counts, are skipped by _eligible_online_clients,
       persist 'not_logged_in' across days in BrowserManagerModel (without marking quota-used or 18h cooldown),
       render crimson 'G 未登录' pill & filter under 'gpt_not_logged_in' in BrowserManagerTabWidget,
       and auto-clear when the browser reports logged_in=True!
    3) Mid-batch 'logged_out' / NOT_LOGGED_IN anomaly immediately tags 'GPT 未登录', requeues tasks to pending
       without burning attempts, and does NOT create an 18h cooldown record.
    """
    import types
    import time as _t
    from models.browser_manager_model import BrowserManagerModel
    from models.gpt_image_model import GPT_STAGE_KEYFRAMES
    from views.browser_manager_tab import BrowserManagerTabWidget

    with tempfile.TemporaryDirectory() as tmp:
        ws = Path(tmp) / "ws"
        root = Path(tmp) / "gpt_root"
        ws.mkdir(parents=True)
        root.mkdir(parents=True)

        bm = BrowserManagerModel(ws)
        p_ok = bm.add_profile({
            "remark": "健康账号1",
            "profile_dir": "Profile 1",
            "instance_id": "FC-OK1",
            "email": "ok1@test.com",
        })
        p_zero = bm.add_profile({
            "remark": "0次限额号",
            "profile_dir": "Profile 2",
            "instance_id": "FC-ZERO2",
            "email": "zero2@test.com",
        })
        p_nologin = bm.add_profile({
            "remark": "未登录号",
            "profile_dir": "Profile 3",
            "instance_id": "FC-NOLOG3",
            "email": "nolog3@test.com",
        })

        fake_clients = [
            {
                "client_id": "FC-OK1@gpt",
                "instance_id": "FC-OK1",
                "email": "ok1@test.com",
                "platform": "chatgpt",
                "url": "https://chatgpt.com/",
                "page_ready": True,
                "logged_in": True,
                "login_reason": "",
            },
            {
                "client_id": "FC-ZERO2@gpt",
                "instance_id": "FC-ZERO2",
                "email": "zero2@test.com",
                "platform": "chatgpt",
                "url": "https://chatgpt.com/",
                "page_ready": True,
                "logged_in": True,
                "login_reason": "",
            },
            {
                "client_id": "FC-NOLOG3@gpt",
                "instance_id": "FC-NOLOG3",
                "email": "nolog3@test.com",
                "platform": "chatgpt",
                "url": "https://chatgpt.com/",
                "page_ready": False,
                "logged_in": False,
                "login_reason": "页面顶部显示「登录 / 免费注册」（未登录）",
            },
        ]
        ps = PluginServer(port=0)
        ps.get_online_clients = lambda platform=None: [
            c for c in fake_clients if platform is None or c.get("platform") == platform
        ]
        ps.get_client = lambda cid: next((c for c in fake_clients if c.get("client_id") == cid), None)

        mw = types.SimpleNamespace(browser_manager_model=bm, browser_manager_tab=None, gpt_image_tab=None)
        bm_tab = BrowserManagerTabWidget(bm, ps, main_window=mw)
        mw.browser_manager_tab = bm_tab
        gpt_tab = GptImageTabWidget(ps, config_manager=None, main_window=mw)
        gpt_tab.model = GptImageModel(ws)
        gpt_tab.model.set_projects_root_dir(root)
        mw.gpt_image_tab = gpt_tab

        try:
            # 1) Logged-out client connecting via BrowserManagerTab -> persistent GPT not_logged_in (NO quota used!)
            bm_tab.on_client_online_or_updated(fake_clients[2])
            q_nl_today = bm.get_today_gpt_quota(p_nologin, date_str="2026-12-07")
            assert q_nl_today["state"] == "not_logged_in", f"Expected not_logged_in, got {q_nl_today}"
            assert q_nl_today["used"] == 0 and q_nl_today["remaining"] == 0
            # Must persist to next day until logged back in!
            q_nl_next_day = bm.get_today_gpt_quota(p_nologin, date_str="2026-12-08")
            assert q_nl_next_day["state"] == "not_logged_in", "GPT not_logged_in must persist across days!"

            # Wave profile filtering skips not_logged_in
            elig_profs, skipped_profs = bm.filter_and_order_gpt_profiles_for_wave([p_ok, p_zero, p_nologin])
            assert p_nologin["id"] in {p["id"] for p in skipped_profs}
            assert p_nologin["id"] not in {p["id"] for p in elig_profs}

            # BrowserManagerTab filter 'gpt_not_logged_in' shows ONLY p_nologin, and status cell shows 未登录
            bm_tab.refresh_table()
            idx_nl = bm_tab.combo_quota_filter.findData("gpt_not_logged_in")
            assert idx_nl >= 0, "combo_quota_filter must include gpt_not_logged_in!"
            bm_tab.combo_quota_filter.setCurrentIndex(idx_nl)
            filtered_nl = bm_tab._filtered_profiles()
            assert [p["id"] for p in filtered_nl] == [p_nologin["id"]]
            bm_tab.refresh_table()
            st_text = bm_tab.tbl_profiles.item(0, bm_tab.COL_STATUS).text()
            assert "未登录" in st_text, f"Expected 未登录 in status cell, got {st_text!r}"
            bm_tab.combo_quota_filter.setCurrentIndex(0)

            # 2) Wave page_ready check MUST exclude logged_in=False so wave does NOT stall 90s!
            gpt_tab._wave_ready_cids = {"FC-OK1@gpt", "FC-ZERO2@gpt", "FC-NOLOG3@gpt"}
            rc = gpt_tab._wave_page_ready_counts()
            assert rc["not_logged_in"] == 1
            assert rc["not_ready"] == 0, f"Logged-out browser must NEVER block not_ready: {rc}"
            assert rc["ready"] == 2

            # _eligible_online_clients skips FC-NOLOG3@gpt cleanly
            ok_cs, anom_cs = gpt_tab._eligible_online_clients()
            assert {c["client_id"] for c in ok_cs} == {"FC-OK1@gpt", "FC-ZERO2@gpt"}
            assert gpt_tab._last_client_filter_stats["not_logged_in"] == 1

            # 3) Rolling 24h 0-image quota tooltip ('11:13 前还可生成 0 张图像') with exact cooldown_until (~2.5h)
            tasks = gpt_tab.model.add_tasks([
                {"name": "01_零次测试", "prompt": "p1", "project_name": "01_Test", "stage": GPT_STAGE_KEYFRAMES},
                {"name": "02_未登录测试", "prompt": "p2", "project_name": "01_Test", "stage": GPT_STAGE_KEYFRAMES},
            ])
            t1_id, t2_id = tasks[0]["id"], tasks[1]["id"]
            gpt_tab._is_running = True
            gpt_tab._wave_active = True
            gpt_tab._active_batches["b_zero"] = {
                "client_id": "FC-ZERO2@gpt",
                "account_key": "FC-ZERO2",
                "email": "zero2@test.com",
                "profile_id": p_zero["id"],
                "task_ids": [t1_id],
            }
            gpt_tab.model.update_task(t1_id, status="running", assigned_client="FC-ZERO2@gpt")

            target_until = _t.time() + 2.5 * 3600.0
            gpt_tab._on_hosted_event({
                "client_id": "FC-ZERO2@gpt",
                "type": "gpt_task_status",
                "message": {
                    "batch_id": "b_zero",
                    "task_id": t1_id,
                    "status": "failed",
                    "reason": "quota_exceeded",
                    "hard_stop": True,
                    "error": "ChatGPT 图像配额已用完（11:13 前还可生成 0 张图像）",
                    "reset_time": "11:13",
                    "cooldown_hours": 2.5,
                    "cooldown_until": target_until,
                },
            })
            # Exact rolling cooldown (~2.5h, NOT 18h!) in both GptImageModel and BrowserManagerModel!
            anom_rec = gpt_tab.model.get_today_anomaly("FC-ZERO2")
            assert anom_rec is not None
            assert 2.2 <= anom_rec["cooldown_hours"] <= 2.8, f"Expected ~2.5h rolling cooldown, got {anom_rec}"
            bm_q_zero = bm.get_today_gpt_quota(p_zero)
            assert bm_q_zero["state"] == "cooldown"
            assert abs(bm_q_zero["cooldown_until"] - target_until) < 120.0, f"BrowserManager cooldown_until mismatch: {bm_q_zero}"
            # Task t1 requeued back to pending WITHOUT burning attempts!
            t1_after = gpt_tab.model.get_task(t1_id)
            assert t1_after["status"] == "pending", f"Expected t1 requeued pending, got {t1_after}"
            assert int(t1_after["attempts"]) == 0, f"Quota skip should not burn task attempts: {t1_after}"
            # Healthy sibling FC-OK1 is completely untouched!
            assert gpt_tab.model.get_today_anomaly("FC-OK1") is None

            # 4) Mid-batch logged_out event tags GPT not_logged_in (NO 18h cooldown!) and requeues t2 to pending!
            p_mid = bm.add_profile({
                "remark": "中途掉登录号",
                "profile_dir": "Profile 4",
                "instance_id": "FC-MID4",
                "email": "mid4@test.com",
            })
            gpt_tab._active_batches["b_mid"] = {
                "client_id": "FC-MID4@gpt",
                "account_key": "FC-MID4",
                "email": "mid4@test.com",
                "profile_id": p_mid["id"],
                "task_ids": [t2_id],
            }
            gpt_tab.model.update_task(t2_id, status="running", assigned_client="FC-MID4@gpt")
            gpt_tab._on_hosted_event({
                "client_id": "FC-MID4@gpt",
                "type": "gpt_account_anomaly",
                "message": {
                    "batch_id": "b_mid",
                    "task_id": t2_id,
                    "instance_id": "FC-MID4",
                    "email": "mid4@test.com",
                    "reason": "logged_out",
                    "error_code": "NOT_LOGGED_IN",
                    "logged_in": False,
                    "login_reason": "ChatGPT 弹出要求登录弹窗（未登录）",
                    "message": "ChatGPT 弹出要求登录弹窗（未登录）",
                    "hard_stop": True,
                },
            })
            assert bm.is_gpt_not_logged_in(p_mid) is True
            assert gpt_tab.model.get_today_anomaly("FC-MID4") is None, "Not-logged-in must NOT create 18h cooldown!"
            assert gpt_tab.model.get_task(t2_id)["status"] == "pending"
            assert int(gpt_tab.model.get_task(t2_id)["attempts"]) == 0

            # 5) Re-logging into ChatGPT (logged_in=True) automatically clears GPT not_logged_in!
            fake_clients[2]["logged_in"] = True
            fake_clients[2]["login_reason"] = ""
            fake_clients[2]["page_ready"] = True
            bm_tab.on_client_online_or_updated(fake_clients[2])
            assert bm.is_gpt_not_logged_in(p_nologin) is False
            assert bm.get_today_gpt_quota(p_nologin)["state"] == "available"
        finally:
            gpt_tab._is_running = False
            gpt_tab._wave_active = False
            gpt_tab._active_batches.clear()
            gpt_tab.cleanup()
            gpt_tab.close()
            bm_tab.close()
            ps.stop()

    print("PASS - Test 18: GPT rolling 24h 0-image cooldown & persistent GPT not_logged_in skip/tagging/auto-clear")


def test_19_fixed_slot_manifest_duplicates_orphan_audit_and_allocation_plan(app: QApplication):
    """Fixed persistent slots (assets & keyframes), scoped replace, in-place upsert, sibling stem isolation,
    duplicate/missing/orphan detection, 1-click dedup, status filter, MCP slot_audit, and allocation preview/Col 5."""
    from unittest.mock import patch
    from models.gpt_image_model import (
        GPT_STAGE_ASSETS,
        GPT_STAGE_KEYFRAMES,
        SLOTS_MANIFEST_FILENAME,
    )
    from services.mcp_core import FlowCueMCPCore
    from views.gpt_image_review_dialog import GptImageReviewDialog
    from views.gpt_image_tab import GptAllocationPlanDialog

    def _write_png(fp: Path, color=(30, 120, 210)):
        fp.write_bytes(_png_bytes(color=color))

    with tempfile.TemporaryDirectory() as tmp:
        ws = Path(tmp) / "ws"
        root = Path(tmp) / "gpt_root"
        ws.mkdir(parents=True)
        root.mkdir(parents=True)
        cm = ConfigManager(ws)

        p1 = "01_职场20资产固定占位"
        p2 = "02_隔离项目"

        m = GptImageModel(cm.workspace_dir)
        m.set_projects_root_dir(root)

        # 1) Create 20 fixed asset slots + 3 keyframe slots for p1, plus 2 assets for p2
        asset_items = [
            {"name": f"A{i:02d}_职场资产{i}", "prompt": f"asset prompt {i}", "project_name": p1, "stage": GPT_STAGE_ASSETS}
            for i in range(1, 21)
        ]
        added_assets = m.add_tasks(asset_items)
        assert len(added_assets) == 20
        assert [t["slot_order"] for t in added_assets] == list(range(1, 21))

        kf_items = [
            {"name": f"{i:02d}_剧情镜{i}", "prompt": f"kf prompt {i}", "project_name": p1, "stage": GPT_STAGE_KEYFRAMES}
            for i in range(1, 4)
        ]
        m.add_tasks(kf_items)
        m.add_tasks([
            {"name": "P2_Asset1", "prompt": "p2a1", "project_name": p2, "stage": GPT_STAGE_ASSETS},
            {"name": "P2_Asset2", "prompt": "p2a2", "project_name": p2, "stage": GPT_STAGE_ASSETS},
        ])

        manifest_p1 = root / p1 / SLOTS_MANIFEST_FILENAME
        assert manifest_p1.is_file(), "gpt_slots_manifest.json must be persisted inside project directory"

        # 2) Scoped replace_existing=True on p1 keyframes or p2 assets MUST NOT wipe p1's 20 fixed asset slots!
        m.add_tasks(
            [{"name": "01_新关键帧", "prompt": "new kf", "project_name": p1, "stage": GPT_STAGE_KEYFRAMES}],
            replace_existing=True,
        )
        m.add_tasks(
            [{"name": "P2_OnlyOne", "prompt": "p2 new", "project_name": p2, "stage": GPT_STAGE_ASSETS}],
            replace_existing=True,
        )
        p1_assets_after = [t for t in m.tasks if t["project_name"] == p1 and t["stage"] == GPT_STAGE_ASSETS]
        assert len(p1_assets_after) == 20, f"Scoped replace must preserve p1's 20 asset slots, got {len(p1_assets_after)}"

        # 3) Non-replace re-import of same-named assets updates in-place (still 20, NEVER duplicates to 40!)
        m.add_tasks([
            {"name": "A01_职场资产1", "prompt": "updated prompt 1", "project_name": p1, "stage": GPT_STAGE_ASSETS},
            {"name": "A02_职场资产2", "prompt": "updated prompt 2", "project_name": p1, "stage": GPT_STAGE_ASSETS},
        ], replace_existing=False)
        p1_assets_after = [t for t in m.tasks if t["project_name"] == p1 and t["stage"] == GPT_STAGE_ASSETS]
        assert len(p1_assets_after) == 20
        assert next(t for t in p1_assets_after if t["name"] == "A01_职场资产1")["prompt"] == "updated prompt 1"

        # 4) Sibling stem isolation: S1_Room vs S1_Room_2 must NOT steal each other's files
        sib_tasks = m.add_tasks([
            {"name": "S1_Room", "prompt": "room 1", "project_name": p2, "stage": GPT_STAGE_ASSETS},
            {"name": "S1_Room_2", "prompt": "room 2", "project_name": p2, "stage": GPT_STAGE_ASSETS},
        ])
        p2_assets_dir = m.get_stage_dir(p2, GPT_STAGE_ASSETS)
        p2_assets_dir.mkdir(parents=True, exist_ok=True)
        _write_png(p2_assets_dir / "S1_Room.png", (10, 20, 30))
        _write_png(p2_assets_dir / "S1_Room_2.png", (40, 50, 60))
        assert [Path(fp).name for fp in m.find_task_existing_files(sib_tasks[0])] == ["S1_Room.png"]
        assert [Path(fp).name for fp in m.find_task_existing_files(sib_tasks[1])] == ["S1_Room_2.png"]

        # 5) Save 1 image to A01, 2 images (duplicate!) to A02; delete A01 on disk -> slot stays & becomes missing!
        t_a01 = next(t for t in p1_assets_after if t["name"] == "A01_职场资产1")
        t_a02 = next(t for t in p1_assets_after if t["name"] == "A02_职场资产2")
        t_a03 = next(t for t in p1_assets_after if t["name"] == "A03_职场资产3")
        t_a20 = next(t for t in p1_assets_after if t["name"] == "A20_职场资产20")

        saved_a01 = m.save_generated_images(t_a01["id"], [_data_url_png((200, 10, 10))])
        saved_a02 = m.save_generated_images(t_a02["id"], [_data_url_png((10, 200, 10)), _data_url_png((10, 10, 200))])
        m.save_generated_images(t_a03["id"], [_data_url_png((120, 120, 120))])
        assert len(saved_a02) == 2
        assert "重复完成" in (m.get_task(t_a02["id"])["message"] or "")

        # Delete A01 image directly on disk -> slot MUST NOT disappear!
        Path(saved_a01[0]).unlink()
        m.sync_disk_slots(p1)
        a01_now = m.get_task(t_a01["id"])
        assert a01_now is not None and a01_now["status"] == "pending"
        assert len([t for t in m.tasks if t["project_name"] == p1 and t["stage"] == GPT_STAGE_ASSETS]) == 20

        # Simulate wiped global task file -> fresh model hydrates all 20 fixed slots from gpt_slots_manifest.json!
        m.tasks = [t for t in m.tasks if t["project_name"] != p1]
        m.save(sync_manifests=False)
        m2 = GptImageModel(cm.workspace_dir)
        p1_hydrated = [t for t in m2.tasks if t["project_name"] == p1 and t["stage"] == GPT_STAGE_ASSETS]
        assert len(p1_hydrated) == 20, f"Manifest hydration must restore all 20 fixed slots, got {len(p1_hydrated)}"

        # Explicit user deletion removes A20 from BOTH queue and manifest (does NOT resurrect on reload!)
        t_a20_id = next(t["id"] for t in p1_hydrated if t["name"] == "A20_职场资产20")
        m2.delete_tasks([t_a20_id], mode="ids")
        m3 = GptImageModel(cm.workspace_dir)
        p1_after_del = [t for t in m3.tasks if t["project_name"] == p1 and t["stage"] == GPT_STAGE_ASSETS]
        assert len(p1_after_del) == 19
        assert all(t["name"] != "A20_职场资产20" for t in p1_after_del)

        # 6) Place 1 loose orphan PNG outside manifest + mark A04 failed -> verify audit & MCP slot_audit
        p1_assets_dir = m3.get_stage_dir(p1, GPT_STAGE_ASSETS)
        orphan_fp = p1_assets_dir / "loose_extra_file.png"
        _write_png(orphan_fp, (255, 165, 0))
        t_a04 = next(t for t in p1_after_del if t["name"] == "A04_职场资产4")
        m3.update_task(t_a04["id"], status="failed", message="网络超时", attempts=1, assigned_client="FC-ERR1@gpt")

        audit = m3.get_stage_slot_audit(p1, GPT_STAGE_ASSETS)
        assert audit["total_slots"] == 19
        assert audit["completed_single"] == 1        # A03
        assert audit["completed_duplicate"] == 1     # A02 (2 files)
        assert audit["completed_total"] == 2
        assert audit["failed"] == 1                  # A04
        assert audit["pending_missing"] == 16        # 19 - 2 - 1
        assert audit["orphan_disk_count"] == 1
        assert Path(audit["orphan_disk_files"][0]).name == "loose_extra_file.png"

        mcp = FlowCueMCPCore(cm.workspace_dir, notify_ui=False)
        mcp_res = mcp.list_gpt_image_tasks(project_name=p1, stage=GPT_STAGE_ASSETS)
        assert mcp_res["slot_audit"]["total_slots"] == 19
        assert mcp_res["slot_audit"]["completed_duplicate"] == 1
        assert mcp_res["slot_audit"]["orphan_disk_count"] == 1
        a02_mcp = next(x for x in mcp_res["tasks"] if x["name"] == "A02_职场资产2")
        assert a02_mcp["is_duplicate"] is True and a02_mcp["file_count"] == 2

        # 7) UI checks: GptImageTabWidget fixed slots, duplicate/orphan badges, filters, Col 5, Allocation dialog, Review dialog
        ps = PluginServer(port=0)
        mw = type("_MW19", (), {"workspace_dir": str(cm.workspace_dir)})()
        tab = GptImageTabWidget(ps, cm, mw)
        try:
            tab.model.load()
            tab._current_project_name = p1
            tab._current_stage = GPT_STAGE_ASSETS
            tab.stage_tab_bar.setCurrentIndex(0)
            tab.refresh_all()
            app.processEvents()

            assert tab.minimumSizeHint().width() <= 1100, f"GptImageTabWidget minWidth={tab.minimumSizeHint().width()} > 1100!"
            assert tab.tbl_tasks.rowCount() == 20, f"Expected 19 fixed slots + 1 orphan row = 20 rows, got {tab.tbl_tasks.rowCount()}"
            assert "固定占位 19" in tab.lbl_slot_audit.text()
            assert "重复多图 1" in tab.lbl_slot_audit.text()
            assert "清单外散图 1" in tab.lbl_slot_audit.text()
            assert "⚠️重1" in tab.stage_tab_bar.tabText(0)

            # Row checks: #01 missing, #02 duplicate, #03 single done, #04 failed, last row orphan
            assert tab.tbl_tasks.item(0, 1).text() == "#01"
            assert "未完成" in tab.tbl_tasks.item(0, 7).text()
            assert "缺图" in tab.tbl_tasks.item(0, 8).text()
            assert tab.tbl_tasks.item(1, 1).text() == "#02"
            assert "重复完成 (2张)" in tab.tbl_tasks.item(1, 7).text()
            assert "重复 2张" in tab.tbl_tasks.item(1, 8).text()
            assert "已完成 (1张)" in tab.tbl_tasks.item(2, 7).text()
            assert "失败" in tab.tbl_tasks.item(3, 7).text()
            assert "FC-ERR1" in tab.tbl_tasks.item(3, 5).text()
            assert tab.tbl_tasks.item(19, 1).text() == "❓外"
            assert "额外多余图" in tab.tbl_tasks.item(19, 7).text()

            # Status filter checks
            for flt_val, expected_rows in [("duplicate", 1), ("failed", 1), ("orphan", 1), ("done", 2), ("incomplete", 17), ("all", 20)]:
                f_idx = tab.combo_slot_status_filter.findData(flt_val)
                assert f_idx >= 0
                tab.combo_slot_status_filter.setCurrentIndex(f_idx)
                app.processEvents()
                assert tab.tbl_tasks.rowCount() == expected_rows, f"Filter '{flt_val}' expected {expected_rows} rows, got {tab.tbl_tasks.rowCount()}"
            tab.combo_slot_status_filter.setCurrentIndex(tab.combo_slot_status_filter.findData("all"))
            app.processEvents()

            # current_stage scope returns ONLY p1's assets (16 pending), never p1 keyframes or p2!
            sc_idx = tab.combo_run_scope.findData("current_stage")
            assert sc_idx >= 0
            tab.combo_run_scope.setCurrentIndex(sc_idx)
            app.processEvents()
            scoped_pending = tab._tasks_for_scope_by_status("pending")
            assert len(scoped_pending) == 16
            assert all(t["project_name"] == p1 and t["stage"] == GPT_STAGE_ASSETS for t in scoped_pending)

            # Allocation plan preview + GptAllocationPlanDialog + live Col 5 queue position
            mock_clients = [
                {"client_id": "FC-A1@gpt", "instance_id": "FC-A1", "platform": "chatgpt", "email": "a1@test.com", "logged_in": True, "page_ready": True},
                {"client_id": "FC-A2@gpt", "instance_id": "FC-A2", "platform": "chatgpt", "email": "a2@test.com", "logged_in": True, "page_ready": True},
            ]
            tab.model.update_settings(max_tasks_per_account=3)
            tab.spin_max_per_acc.setValue(3)
            with patch.object(ps, "get_online_clients", return_value=mock_clients):
                plan = tab.build_allocation_plan(scope="current_stage", include_failed=False)
                assert plan["total_slots"] == 19
                assert plan["pending_count"] == 16
                assert plan["failed_count"] == 1
                assert plan["assigned_task_count"] == 6
                assert plan["unassigned_overflow_count"] == 10
                assert len(plan["assignments"]) == 2
                assert len(plan["assignments"][0]["tasks"]) == 3
                assert len(plan["assignments"][1]["tasks"]) == 3

                plan_dlg = GptAllocationPlanDialog(plan, scope_label=f"{p1} · 绿幕/资产库", parent=tab)
                assert plan_dlg.tbl_plan.rowCount() == 2
                assert "固定占位 19" in plan_dlg.lbl_hdr.text()
                assert "待生成 16" in plan_dlg.lbl_hdr.text()
                plan_dlg.close()

            # Active batch Col 5 rendering (`🔄 1/2 · FC-A1`, `📋 2/2 · FC-A1`)
            t0_id = scoped_pending[0]["id"]
            t1_id = scoped_pending[1]["id"]
            tab.model.update_task(t0_id, status="running", assigned_client="FC-A1@gpt", attempts=1)
            tab._active_batches["b_test"] = {"client_id": "FC-A1@gpt", "task_ids": [t0_id, t1_id]}
            tab.refresh_table()
            app.processEvents()
            col5_r0 = tab.tbl_tasks.item(0, 5).text()
            assert "1/2" in col5_r0 and "FC-A1" in col5_r0, f"Unexpected Col 5 running text: {col5_r0}"
            tab._active_batches.clear()
            tab.model.update_task(t0_id, status="pending", assigned_client="", attempts=1)
            tab.refresh_table()
            assert "待重派" in tab.tbl_tasks.item(0, 5).text()

            # Review dialog shows #02 资产, ⚠️ 重复 2张, and ❓清单外
            rdlg = GptImageReviewDialog(tab.model, initial_project=p1, initial_stage=GPT_STAGE_ASSETS, parent=tab)
            rdlg.show()
            app.processEvents()
            assert "固定占位 19" in rdlg.lbl_gallery_hdr.text()
            assert "重复多图 1" in rdlg.lbl_gallery_hdr.text()
            assert "清单外散图 1" in rdlg.lbl_gallery_hdr.text()
            t_a02_id = next(t["id"] for t in tab.model.tasks if t["project_name"] == p1 and t["name"] == "A02_职场资产2")
            card_a02 = rdlg._cards_by_key.get(f"task::{t_a02_id}")
            assert card_a02 is not None
            assert "#02 资产" in card_a02._st_pill.text()
            assert "重复 2张" in card_a02._multi_pill.text()
            orphan_card = rdlg._cards_by_key.get(f"disk::{GPT_STAGE_ASSETS}::loose_extra_file")
            assert orphan_card is not None
            assert "清单外" in orphan_card._st_pill.text()
            rdlg.close()

            # 1-click deduplication keeps primary image and restores single-image completed state!
            dedup_res = tab.model.keep_primary_image_for_task(t_a02_id)
            assert dedup_res["ok"] is True and dedup_res["removed_count"] == 1
            tab.refresh_all()
            app.processEvents()
            assert "已完成 (1张)" in tab.tbl_tasks.item(1, 7).text()
            assert tab.model.get_stage_slot_audit(p1, GPT_STAGE_ASSETS)["completed_duplicate"] == 0
        finally:
            tab.cleanup()
            tab.close()
            ps.stop()

    print("PASS - Test 19: Fixed-slot manifest persistence, sibling stem isolation, duplicate/orphan audit, filters & allocation plan")


def test_20_anti_cross_task_keyframe_naming_ownership_and_sha256_guard(app: QApplication):
    """End-to-end anti-cross-contamination verification:
    1) Leading-number keyframe names (`01_开场`, `05_反转`, `04-加_补拍`) keep exact slot numbers without shifting;
       re-importing `05_反转_重画` updates slot `05` in-place instead of creating `06`!
    2) Strict `get_task_by_id` + project/stage/slot echo verification prevent cross-project overwrites.
    3) SHA-256 cross-task collision guard intercepts identical image bytes (A -> B leak) BEFORE touching disk,
       halts the polluted browser tab (`stop_gpt_tasks`), and requeues B & C cleanly without 18h cooldown!
    4) Stale closed `batch_id` or wrong `client_id`/`task_id` results are rejected without corrupting slots.
    """
    import random
    from models.gpt_image_model import (
        CrossTaskImageCollisionError,
        GPT_STAGE_KEYFRAMES,
        extract_leading_keyframe_slot_label,
    )

    def _realistic_png_data_url(seed: int) -> str:
        """Generates a unique >12KB noisy PNG (representing a real ChatGPT output > CROSS_TASK_DUP_MIN_BYTES)."""
        rng = random.Random(seed)
        raw_pixels = bytes(rng.getrandbits(8) for _ in range(96 * 96 * 3))
        im = Image.frombytes("RGB", (96, 96), raw_pixels)
        buf = io.BytesIO()
        im.save(buf, format="PNG")
        png_bytes = buf.getvalue()
        assert len(png_bytes) > 10000, f"Expected >10KB realistic fixture, got {len(png_bytes)}"
        return f"data:image/png;base64,{base64.b64encode(png_bytes).decode('ascii')}"

    # 1) Leading keyframe slot label extraction
    assert extract_leading_keyframe_slot_label("05_反转近景") == "05"
    assert extract_leading_keyframe_slot_label("04-加_补拍过渡") == "04-加"
    assert extract_leading_keyframe_slot_label("04-加2 补充") == "04-加2"
    assert extract_leading_keyframe_slot_label("B2_SEG01_Intro") == ""

    with tempfile.TemporaryDirectory() as tmp:
        ws = Path(tmp) / "ws"
        root = Path(tmp) / "gpt_root"
        ws.mkdir(parents=True)
        root.mkdir(parents=True)
        cm = ConfigManager(ws)

        ps = PluginServer(port=0)
        mw = type("_MW20", (), {"workspace_dir": str(cm.workspace_dir)})()
        tab = GptImageTabWidget(ps, cm, mw)
        try:
            tab.model.set_projects_root_dir(root)
            p_a = "P01_防串图项目A"
            p_b = "P02_防串图项目B"

            # Leading-numbered keyframes keep exact slots (01, 02, 05, 04-加) even with gaps!
            kfs_a = tab.model.add_tasks([
                {"project_name": p_a, "stage": GPT_STAGE_KEYFRAMES, "name": "01_开场", "prompt": "scene A1"},
                {"project_name": p_a, "stage": GPT_STAGE_KEYFRAMES, "name": "02_冲突", "prompt": "scene A2"},
                {"project_name": p_a, "stage": GPT_STAGE_KEYFRAMES, "name": "05_大反转", "prompt": "scene A5"},
                {"project_name": p_a, "stage": GPT_STAGE_KEYFRAMES, "name": "04-加_补拍", "prompt": "scene A4 add"},
            ])
            assert [t["output_filename"] for t in kfs_a] == ["01", "02", "05", "04-加"]

            # Re-importing `05_大反转_改版` updates slot 05 in-place (count stays 4, NEVER shifts to 06!)
            tab.model.add_tasks([
                {"project_name": p_a, "stage": GPT_STAGE_KEYFRAMES, "name": "05_大反转_改版", "prompt": "scene A5 v2"},
            ], replace_existing=False)
            p_a_kfs = [t for t in tab.model.tasks if t["project_name"] == p_a and t["stage"] == GPT_STAGE_KEYFRAMES]
            assert len(p_a_kfs) == 4
            assert next(t for t in p_a_kfs if t["output_filename"] == "05")["prompt"] == "scene A5 v2"

            # Project B also has slot `01` — strict ID lookup & expected_project_name prevent cross-project overwrite!
            kfs_b = tab.model.add_tasks([
                {"project_name": p_b, "stage": GPT_STAGE_KEYFRAMES, "name": "01_开场", "prompt": "scene B1"},
            ])
            assert tab.model.get_task_by_id("01_开场") is None, "get_task_by_id MUST NOT fall back to matching by name!"
            try:
                tab.model.save_generated_images(
                    kfs_a[0]["id"],
                    [_realistic_png_data_url(101)],
                    expected_project_name=p_b,
                )
                assert False, "Expected ValueError on mismatched project_name!"
            except ValueError as e:
                assert "不一致" in str(e)

            # 2) Simulate 3-task batch [A(01), B(02), C(05)] on one browser where B mistakenly returns A's exact image!
            img_a = _realistic_png_data_url(1001)
            img_b = _realistic_png_data_url(2002)
            t1, t2, t3 = kfs_a[0]["id"], kfs_a[1]["id"], kfs_a[2]["id"]

            sent_rpcs = []
            ps.send_rpc_action = lambda cid, act, params=None: sent_rpcs.append((cid, act, params)) or True

            tab._is_running = True
            tab._wave_active = True
            tab._active_batches["batch_abc"] = {
                "client_id": "FC-MIX1@gpt",
                "account_key": "FC-MIX1",
                "email": "mix1@test.com",
                "profile_id": "prof_mix1",
                "task_ids": [t1, t2, t3],
            }
            for tid in (t1, t2, t3):
                tab.model.update_task(tid, status="running", assigned_client="FC-MIX1@gpt")

            # Task A (01) succeeds with img_a -> saved cleanly to 01.png
            tab._on_hosted_event({
                "client_id": "FC-MIX1@gpt",
                "type": "gpt_task_result",
                "message": {
                    "batch_id": "batch_abc",
                    "task_id": t1,
                    "project_name": p_a,
                    "stage": GPT_STAGE_KEYFRAMES,
                    "slot_label": "01",
                    "images": [{"data_url": img_a}],
                },
            })
            assert (root / p_a / "03_剧情关键帧_Batch2" / "01.png").is_file()
            assert tab.model.get_task_by_id(t1)["status"] == "success"

            # Wrong client or wrong task_id outside batch -> REJECTED!
            tab._on_hosted_event({
                "client_id": "FC-WRONG@gpt",
                "type": "gpt_task_result",
                "message": {
                    "batch_id": "batch_abc",
                    "task_id": t2,
                    "images": [{"data_url": img_b}],
                },
            })
            assert not (root / p_a / "03_剧情关键帧_Batch2" / "02.png").exists(), "Wrong client_id result must be rejected!"

            # Task B (02) mistakenly delivers img_a (exact SHA-256 duplicate of Task A!) -> INTERCEPTED!
            tab._on_hosted_event({
                "client_id": "FC-MIX1@gpt",
                "type": "gpt_task_result",
                "message": {
                    "batch_id": "batch_abc",
                    "task_id": t2,
                    "project_name": p_a,
                    "stage": GPT_STAGE_KEYFRAMES,
                    "slot_label": "02",
                    "images": [{"data_url": img_a}],
                },
            })
            assert not (root / p_a / "03_剧情关键帧_Batch2" / "02.png").exists(), "Duplicate cross-task image MUST NOT be written to 02.png!"
            assert any(act == "stop_gpt_tasks" and cid == "FC-MIX1@gpt" for cid, act, _p in sent_rpcs), "Polluted browser must be sent stop_gpt_tasks!"
            assert "batch_abc" not in tab._active_batches and "batch_abc" in tab._closed_batch_ids
            # Both B & C safely requeued to pending with 0 attempts burned and NO 18h cooldown!
            assert tab.model.get_task_by_id(t2)["status"] == "pending"
            assert tab.model.get_task_by_id(t3)["status"] == "pending"
            assert int(tab.model.get_task_by_id(t2)["attempts"]) == 0
            assert tab.model.get_today_anomaly("FC-MIX1") is None, "Isolation abort must NOT impose 18h cooldown!"

            # Late stale result arriving on closed `batch_abc` -> REJECTED!
            tab._on_hosted_event({
                "client_id": "FC-MIX1@gpt",
                "type": "gpt_task_result",
                "message": {
                    "batch_id": "batch_abc",
                    "task_id": t2,
                    "images": [{"data_url": img_b}],
                },
            })
            assert not (root / p_a / "03_剧情关键帧_Batch2" / "02.png").exists(), "Closed batch stale result must be ignored!"

            # Fresh batch on healthy browser with distinct img_b -> saves cleanly to 02.png!
            tab._active_batches["batch_fresh"] = {
                "client_id": "FC-OK2@gpt",
                "account_key": "FC-OK2",
                "email": "ok2@test.com",
                "profile_id": "prof_ok2",
                "task_ids": [t2],
            }
            tab.model.update_task(t2, status="running", assigned_client="FC-OK2@gpt")
            tab._on_hosted_event({
                "client_id": "FC-OK2@gpt",
                "type": "gpt_task_result",
                "message": {
                    "batch_id": "batch_fresh",
                    "task_id": t2,
                    "project_name": p_a,
                    "stage": GPT_STAGE_KEYFRAMES,
                    "slot_label": "02",
                    "images": [{"data_url": img_b}],
                },
            })
            assert (root / p_a / "03_剧情关键帧_Batch2" / "02.png").is_file()
            assert tab.model.get_task_by_id(t2)["status"] == "success"
        finally:
            tab._is_running = False
            tab._wave_active = False
            tab._active_batches.clear()
            tab.cleanup()
            tab.close()
            ps.stop()

    print("PASS - Test 20: Anti-cross-task keyframe naming, strict ID/batch ownership & SHA-256 duplicate interception")


def test_21_v183_file_attachment_limit_cooldown_and_auto_switch_next_account(app: QApplication):
    """v1.8.3:
    1) ChatGPT '你已达到文件附件数量限制 / 升级订阅即可立即添加更多文件，或在 12月8日 22:01 后重试'
       is treated as a hard account cooldown (upload_quota_exceeded) honoring exact ~24h reset timestamp
       in both GptImageModel and BrowserManagerModel.
    2) Interrupted task is safely returned to pending with 0 attempts burned.
    3) Even in non-wave (global) mode while a sibling browser is still running, aborting the cooled-down
       account immediately triggers _dispatch_next_gpt_batch() to fill the vacated slot with the next
       healthy idle account without exceeding concurrency!
    4) Text-only fallback & missing-reset-time default 18h cooldown both work reliably.
    """
    import types
    import time as _t
    from models.browser_manager_model import BrowserManagerModel
    from models.gpt_image_model import ACCOUNT_COOLDOWN_HOURS, GPT_STAGE_KEYFRAMES
    from views.browser_manager_tab import BrowserManagerTabWidget

    with tempfile.TemporaryDirectory() as tmp:
        ws = Path(tmp) / "ws"
        root = Path(tmp) / "gpt_root"
        ws.mkdir(parents=True)
        root.mkdir(parents=True)

        bm = BrowserManagerModel(ws)
        p_lim = bm.add_profile({
            "remark": "附件上限号1",
            "profile_dir": "Profile 11",
            "instance_id": "FC-LIM1",
            "email": "lim1@test.com",
        })
        p_busy = bm.add_profile({
            "remark": "运行中号2",
            "profile_dir": "Profile 12",
            "instance_id": "FC-BUSY2",
            "email": "busy2@test.com",
        })
        p_next = bm.add_profile({
            "remark": "候补健康号3",
            "profile_dir": "Profile 13",
            "instance_id": "FC-NEXT3",
            "email": "next3@test.com",
        })
        p_notime = bm.add_profile({
            "remark": "无时间附件上限号4",
            "profile_dir": "Profile 14",
            "instance_id": "FC-LIM4",
            "email": "lim4@test.com",
        })

        fake_clients = [
            {
                "client_id": "FC-LIM1@gpt",
                "instance_id": "FC-LIM1",
                "email": "lim1@test.com",
                "platform": "chatgpt",
                "url": "https://chatgpt.com/",
                "page_ready": True,
                "logged_in": True,
            },
            {
                "client_id": "FC-BUSY2@gpt",
                "instance_id": "FC-BUSY2",
                "email": "busy2@test.com",
                "platform": "chatgpt",
                "url": "https://chatgpt.com/",
                "page_ready": True,
                "logged_in": True,
            },
            {
                "client_id": "FC-NEXT3@gpt",
                "instance_id": "FC-NEXT3",
                "email": "next3@test.com",
                "platform": "chatgpt",
                "url": "https://chatgpt.com/",
                "page_ready": True,
                "logged_in": True,
            },
        ]
        ps = PluginServer(port=0)
        ps.get_online_clients = lambda platform=None: [
            c for c in fake_clients if platform is None or c.get("platform") == platform
        ]
        ps.get_client = lambda cid: next((c for c in fake_clients if c.get("client_id") == cid), None)

        mw = types.SimpleNamespace(browser_manager_model=bm, browser_manager_tab=None, gpt_image_tab=None)
        bm_tab = BrowserManagerTabWidget(bm, ps, main_window=mw)
        mw.browser_manager_tab = bm_tab
        gpt_tab = GptImageTabWidget(ps, config_manager=None, main_window=mw)
        gpt_tab.model = GptImageModel(ws)
        gpt_tab.model.set_projects_root_dir(root)
        mw.gpt_image_tab = gpt_tab

        try:
            # 1) Text-only fallback check for Chinese & English attachment limit notices
            assert gpt_tab._is_hard_account_stop_failure(
                "task_error",
                "你已达到文件附件数量限制，升级订阅即可立即添加更多文件，或在 12月8日 22:01 后重试",
                False,
            )
            assert gpt_tab._is_hard_account_stop_failure(
                "task_error",
                "You've reached your file attachment limit. Upgrade to add more files.",
                False,
            )

            tasks = gpt_tab.model.add_tasks([
                {"name": "01_附件受限任务", "prompt": "p1", "project_name": "01_Attach", "stage": GPT_STAGE_KEYFRAMES},
                {"name": "02_另一运行中任务", "prompt": "p2", "project_name": "01_Attach", "stage": GPT_STAGE_KEYFRAMES},
            ])
            t1_id, t2_id = tasks[0]["id"], tasks[1]["id"]

            # Simulate non-wave (global) mode with concurrency=2: FC-LIM1 running t1, FC-BUSY2 running t2, FC-NEXT3 idle
            gpt_tab.spin_batch_concurrency.setValue(2)
            gpt_tab._is_running = True
            gpt_tab._wave_active = False
            gpt_tab._run_scope = "all"
            gpt_tab._active_batches["b_lim1"] = {
                "client_id": "FC-LIM1@gpt",
                "account_key": "FC-LIM1",
                "email": "lim1@test.com",
                "profile_id": p_lim["id"],
                "task_ids": [t1_id],
            }
            gpt_tab._active_batches["b_busy2"] = {
                "client_id": "FC-BUSY2@gpt",
                "account_key": "FC-BUSY2",
                "email": "busy2@test.com",
                "profile_id": p_busy["id"],
                "task_ids": [t2_id],
            }
            gpt_tab.model.update_task(t1_id, status="running", assigned_client="FC-LIM1@gpt")
            gpt_tab.model.update_task(t2_id, status="running", assigned_client="FC-BUSY2@gpt")

            # Intercept _dispatch_next_gpt_batch to observe immediate auto-switch to FC-NEXT3
            orig_dispatch = gpt_tab._dispatch_next_gpt_batch
            dispatched_calls = []

            def _tracked_dispatch():
                # Spy on real client selection by temporarily capturing _PrepUploadWorker assignments
                cnt = orig_dispatch()
                dispatched_calls.append(cnt)
                return cnt

            gpt_tab._dispatch_next_gpt_batch = _tracked_dispatch

            # FC-LIM1 hits exact 24.05h attachment limit ("12月8日 22:01")
            target_until = _t.time() + 24.05 * 3600.0
            gpt_tab._on_hosted_event({
                "client_id": "FC-LIM1@gpt",
                "type": "gpt_task_status",
                "message": {
                    "batch_id": "b_lim1",
                    "task_id": t1_id,
                    "status": "failed",
                    "reason": "upload_quota_exceeded",
                    "hard_stop": True,
                    "error": "参考图上传/文件附件已达上限（你已达到文件附件数量限制，冷却至 12月8日 22:01）",
                    "reset_time": "12月8日 22:01",
                    "cooldown_hours": 24.05,
                    "cooldown_until": target_until,
                },
            })

            # Verify exact ~24.05h cooldown in BOTH GptImageModel and BrowserManagerModel
            anom_lim = gpt_tab.model.get_today_anomaly("FC-LIM1")
            assert anom_lim is not None, "FC-LIM1 must be marked in cooldown!"
            assert 23.8 <= anom_lim["cooldown_hours"] <= 24.3, f"Expected ~24.05h cooldown, got {anom_lim}"
            bm_q_lim = bm.get_today_gpt_quota(p_lim)
            assert bm_q_lim["state"] == "cooldown"
            assert abs(bm_q_lim["cooldown_until"] - target_until) < 120.0

            # Task t1 must be cleanly requeued to pending with 0 attempts burned!
            t1_mid = gpt_tab.model.get_task(t1_id)
            assert t1_mid["status"] == "pending", f"Expected t1 requeued pending, got {t1_mid}"
            assert int(t1_mid["attempts"]) == 0, f"Attachment limit skip must not burn attempts: {t1_mid}"

            # Now gpt_batch_finished arrives with halted_by_anomaly=True while FC-BUSY2 is still busy ->
            # MUST immediately skip FC-LIM1 and start t1 on FC-NEXT3!
            gpt_tab._on_hosted_event({
                "client_id": "FC-LIM1@gpt",
                "type": "gpt_batch_finished",
                "message": {
                    "batch_id": "b_lim1",
                    "done_count": 0,
                    "fail_count": 1,
                    "halted_by_anomaly": True,
                },
            })
            assert dispatched_calls == [1], f"Expected immediate 1-slot handoff to FC-NEXT3, got {dispatched_calls}"
            t1_reassigned = gpt_tab.model.get_task(t1_id)
            assert t1_reassigned["status"] == "running"
            assert t1_reassigned["assigned_client"] == "FC-NEXT3@gpt", f"Expected t1 handed off to FC-NEXT3@gpt, got {t1_reassigned}"
            # Wait briefly for background _PrepUploadWorker thread before teardown
            if getattr(gpt_tab, "_prep_worker", None) is not None:
                gpt_tab._prep_worker.wait(3000)

            # 2) Quota feedback without explicit reset_time / cooldown_until -> defaults to 24h (QUOTA_DEFAULT_COOLDOWN_HOURS)
            from models.gpt_image_model import QUOTA_DEFAULT_COOLDOWN_HOURS
            gpt_tab._mark_client_cooldown(
                "FC-LIM4@gpt",
                "upload_quota_exceeded",
                "参考图上传/文件附件已达上限（你已达到文件附件数量限制，触发账号冷却）",
                batch_info={"profile_id": p_notime["id"], "account_key": "FC-LIM4", "email": "lim4@test.com"},
            )
            anom_no_time = gpt_tab.model.get_today_anomaly("FC-LIM4")
            assert anom_no_time is not None and anom_no_time["cooldown_hours"] == QUOTA_DEFAULT_COOLDOWN_HOURS
        finally:
            gpt_tab._is_running = False
            gpt_tab._wave_active = False
            gpt_tab._active_batches.clear()
            gpt_tab.cleanup()
            gpt_tab.close()
            bm_tab.close()
            ps.stop()

    print("PASS - Test 21: v1.8.3 file attachment limit cooldown (exact reset time + auto-switch to next account)")


def test_22_v197_gpt_result_ack_idempotent_retry_watchdog_rescue_and_ext_sync(app: QApplication):
    """v1.9.7:
    1) Receiving gpt_task_result sends back gpt_task_result_ack (ok=True, saved_names=[...]).
    2) Idempotent retry of the same (batch_id, task_id) returns ok=True ACK without writing duplicate _2.png.
    3) Watchdog-expired batches allow rescuing a late gpt_task_result while task is still pending (rescued=True),
       whereas manually stopped batches (_closed_batch_ids) stay strictly blocked (ok=False, reason=closed_batch).
    4) extension_sync.auto_sync_local_extension_dirs detects out-of-date injects/chatgpt-ui.js even if ui.js & version match.
    """
    import io
    from models.config_manager import ConfigManager
    from models.gpt_image_model import GPT_STAGE_ASSETS
    from services.extension_sync import auto_sync_local_extension_dirs, get_bundled_extension_dir, sync_extension_files
    from services.plugin_server import PluginServer
    from views.gpt_image_tab import GptImageTabWidget

    def _make_png_b64(color: tuple[int, int, int]) -> str:
        buf = io.BytesIO()
        Image.new("RGB", (64, 64), color).save(buf, format="PNG")
        return "data:image/png;base64," + base64.b64encode(buf.getvalue()).decode("ascii")

    with tempfile.TemporaryDirectory() as tmp:
        d = Path(tmp)
        cm = ConfigManager(d / "cfg_v197")
        ps = PluginServer(port=0)

        sent_rpcs: list[dict] = []

        class _MockPS:
            def __init__(self):
                self._clients = {
                    "FC-ACK1@gpt": {
                        "client_id": "FC-ACK1@gpt",
                        "instance_id": "FC-ACK1",
                        "platform": "chatgpt",
                        "ext_version": "1.6.16",
                        "email": "ack1@test.com",
                    }
                }
            def get_client(self, cid):
                return self._clients.get(cid)
            def get_online_clients(self, platform=None):
                return list(self._clients.values())
            def send_rpc_action(self, cid, action, params=None, request_id=None):
                sent_rpcs.append({
                    "client_id": cid,
                    "action": action,
                    "params": dict(params or {}),
                    "request_id": request_id,
                })
                return request_id or "req_mock"
            def send_gpt_tasks_to_client(self, *args, **kwargs):
                return True

        mock_ps = _MockPS()
        tab = GptImageTabWidget(mock_ps, config_manager=cm, main_window=None)
        try:
            proj = "P_v197_AckTest"
            tab.model.set_projects_root_dir(d / "gpt_root")
            added = tab.model.add_tasks([
                {"project_name": proj, "stage": GPT_STAGE_ASSETS, "name": "A1_念珠", "prompt": "rosary"},
                {"project_name": proj, "stage": GPT_STAGE_ASSETS, "name": "A2_烛台", "prompt": "candle"},
                {"project_name": proj, "stage": GPT_STAGE_ASSETS, "name": "A3_被停", "prompt": "stopped"},
            ])
            t1, t2, t3 = added[0], added[1], added[2]

            # 1) Normal gpt_task_result -> saves 1 image & sends ok=True ACK
            tab._active_batches["b_ack1"] = {
                "client_id": "FC-ACK1@gpt",
                "account_key": "FC-ACK1",
                "email": "ack1@test.com",
                "task_ids": [t1["id"]],
                "started_at": 1.0,
                "last_activity_at": 1.0,
                "timeout_sec": 300.0,
            }
            img1_b64 = _make_png_b64((0, 255, 0))
            tab._on_hosted_event({
                "client_id": "FC-ACK1@gpt",
                "type": "gpt_task_result",
                "message": {
                    "batch_id": "b_ack1",
                    "task_id": t1["id"],
                    "request_id": "gptres_001",
                    "project_name": proj,
                    "stage": GPT_STAGE_ASSETS,
                    "slot_label": tab.model.get_task_slot_label(t1),
                    "images": [{"data_url": img1_b64}],
                },
            })
            assert len(sent_rpcs) == 1
            assert sent_rpcs[0]["action"] == "gpt_task_result_ack"
            assert sent_rpcs[0]["request_id"] == "gptres_001"
            assert sent_rpcs[0]["params"]["ok"] is True
            assert sent_rpcs[0]["params"]["saved_count"] == 1
            saved_t1 = tab.model.get_task(t1["id"])
            assert saved_t1["status"] == "success" and len(saved_t1["saved_files"]) == 1

            # 2) Idempotent retry of same (batch_id, task_id) with new request_id -> returns ok=True ACK, still ONLY 1 file on disk!
            tab._on_hosted_event({
                "client_id": "FC-ACK1@gpt",
                "type": "gpt_task_result",
                "message": {
                    "batch_id": "b_ack1",
                    "task_id": t1["id"],
                    "request_id": "gptres_001_retry",
                    "project_name": proj,
                    "stage": GPT_STAGE_ASSETS,
                    "slot_label": tab.model.get_task_slot_label(t1),
                    "images": [{"data_url": img1_b64}],
                },
            })
            assert len(sent_rpcs) == 2
            assert sent_rpcs[1]["request_id"] == "gptres_001_retry"
            assert sent_rpcs[1]["params"]["ok"] is True
            assert len(tab.model.get_task(t1["id"])["saved_files"]) == 1, "Retry must NOT create duplicate _2.png!"

            # 3) Watchdog-expired batch rescues late image for pending t2
            tab._record_watchdog_expired_batch_id("b_wdog2")
            img2_b64 = _make_png_b64((255, 0, 128))
            tab._on_hosted_event({
                "client_id": "FC-ACK1@gpt",
                "type": "gpt_task_result",
                "message": {
                    "batch_id": "b_wdog2",
                    "task_id": t2["id"],
                    "request_id": "gptres_002",
                    "project_name": proj,
                    "stage": GPT_STAGE_ASSETS,
                    "slot_label": tab.model.get_task_slot_label(t2),
                    "images": [{"data_url": img2_b64}],
                },
            })
            assert len(sent_rpcs) == 3
            assert sent_rpcs[2]["params"]["ok"] is True and sent_rpcs[2]["params"]["rescued"] is True
            assert tab.model.get_task(t2["id"])["status"] == "success"

            # 4) Manually closed batch MUST reject and return ok=False, retryable=False
            tab._record_closed_batch_id("b_closed3")
            img3_b64 = _make_png_b64((20, 40, 220))
            tab._on_hosted_event({
                "client_id": "FC-ACK1@gpt",
                "type": "gpt_task_result",
                "message": {
                    "batch_id": "b_closed3",
                    "task_id": t3["id"],
                    "request_id": "gptres_003",
                    "project_name": proj,
                    "stage": GPT_STAGE_ASSETS,
                    "slot_label": tab.model.get_task_slot_label(t3),
                    "images": [{"data_url": img3_b64}],
                },
            })
            assert len(sent_rpcs) == 4
            assert sent_rpcs[3]["params"]["ok"] is False
            assert sent_rpcs[3]["params"]["reason"] == "closed_batch"
            assert sent_rpcs[3]["params"]["retryable"] is False
            assert tab.model.get_task(t3["id"])["status"] == "pending"

            # 5) extension_sync detects stale chatgpt-ui.js even when version & ui.js match!
            bundled = get_bundled_extension_dir()
            assert bundled is not None
            fake_ext = d / "custom_ext_dir"
            ok_sync, _ = sync_extension_files(bundled, fake_ext)
            assert ok_sync is True
            (fake_ext / "injects" / "chatgpt-ui.js").write_text("// stale v1.6.16", encoding="utf-8")
            cm.custom_extension_dir = str(fake_ext)
            synced = auto_sync_local_extension_dirs(config_manager=cm)
            assert any(p.resolve() == fake_ext.resolve() for p, _, _ in synced), f"Expected stale chatgpt-ui.js synced, got {synced}"
            assert "1.9.12" in (fake_ext / "injects" / "chatgpt-ui.js").read_text(encoding="utf-8")
        finally:
            tab.cleanup()
            tab.close()
            ps.stop()

    print("PASS - Test 22: v1.9.7 GPT result ACK, idempotent retry, watchdog rescue & full extension sync")


def test_23_v1911_single_browser_rolling_pool_and_new_chat_recovery(app):
    """v1.9.11: Single-browser sliding-window pool (max_online=4, immediate close+replace on finish/anomaly/new_chat_failed/not_logged_in)."""
    import base64
    import io
    import time
    from models.gpt_image_model import GPT_STAGE_ASSETS
    with tempfile.TemporaryDirectory() as td:
        d = Path(td)
        bm = BrowserManagerModel(d)
        profiles = []
        for idx in range(1, 9):
            p = bm.add_profile({
                "browser_type": "chrome",
                "user_data_dir": str(d / f"ud_{idx}"),
                "profile_dir": f"Profile {idx}",
                "remark": f"账号{idx}",
                "group": "GPT",
            })
            bm.update_profile_fields(p["id"], instance_id=f"FC-R{idx:02d}")
            profiles.append(bm.get_profile(p["id"]))

        launched_log: list[str] = []
        closed_log: list[str] = []
        online_clients: dict[str, dict] = {}
        rpc_batches: list[tuple[str, str, list[dict]]] = []

        class _RollingPluginServer:
            def __init__(self):
                self._running = True
            def is_running(self):
                return self._running
            def start(self):
                self._running = True
            def get_online_clients(self, platform=None):
                vals = list(online_clients.values())
                if platform == "chatgpt":
                    return [c for c in vals if c.get("platform") in ("chatgpt", "gpt")]
                return vals
            def get_client(self, cid):
                return online_clients.get(cid)
            def send_gpt_tasks_to_client(self, cid, bid, tasks, settings=None):
                if cid not in online_clients:
                    return False
                rpc_batches.append((cid, bid, list(tasks)))
                return True
            def send_rpc_action(self, cid, action, params=None, request_id=None):
                return True

        def fake_launch(prof, _url):
            launched_log.append(prof["id"])
            return True, "ok"

        def fake_close(prof, _srv, cid):
            closed_log.append(prof["id"])
            if cid:
                online_clients.pop(cid, None)
            return True, "closed"

        def bring_online(idx: int, *, logged_in: bool = True, page_ready: bool = True):
            prof = profiles[idx - 1]
            cid = f"FC-R{idx:02d}@gpt"
            online_clients[cid] = {
                "client_id": cid,
                "instance_id": f"FC-R{idx:02d}",
                "launch_profile_id": prof["id"],
                "email": f"u{idx}@test.com",
                "platform": "chatgpt",
                "logged_in": logged_in,
                "page_ready": page_ready,
                "secondary_tab": False,
            }
            return cid

        ps = _RollingPluginServer()

        class _DummyCfg:
            def __init__(self, root_dir):
                self.workspace_dir = str(root_dir)
                self.data_dir = str(root_dir)

        cm = _DummyCfg(d)

        class _FakeBmTab:
            def __init__(self, model):
                self.model = model
                self._checked_ids = set()
            def get_profiles_for_wave(self, group_name=None, only_checked=False):
                return list(profiles)
            def schedule_refresh(self):
                pass

        class _FakeMw:
            def __init__(self, bm_model, bm_tab):
                self.browser_manager_model = bm_model
                self.browser_manager_tab = bm_tab

        bm.defaults["launch_stagger_sec"] = 0.0
        bm_tab = _FakeBmTab(bm)
        mw = _FakeMw(bm, bm_tab)
        tab = GptImageTabWidget(ps, config_manager=cm, main_window=mw)
        tab.model.update_settings(gpt_quota_mode="fixed", stagger_sec=0.0, max_tasks_per_account=3)
        tab._load_settings_to_ui()
        tab.spin_max_per_acc.setValue(3)

        lease_mgr = BrowserProfileLeaseManager()
        sched = BrowserWaveScheduler(
            bm,
            ps,
            launcher_fn=fake_launch,
            closer_fn=fake_close,
            lease_manager=lease_mgr,
            owner_label="🎨 GPT生图",
            parent=tab,
        )
        sched.log_signal.connect(tab._log)
        sched.client_ready.connect(tab._on_rolling_client_ready)
        all_done_events: list[tuple[bool, str]] = []
        sched.all_finished.connect(lambda ok, msg: (all_done_events.append((ok, msg)), tab._on_wave_all_finished(ok, msg)))
        tab._wave_scheduler = sched

        def _pump(ms: int = 80):
            t0 = time.monotonic()
            while (time.monotonic() - t0) * 1000 < ms:
                app.processEvents()
                time.sleep(0.005)

        def _wait_prep():
            deadline = time.monotonic() + 3.0
            while (tab._prep_in_flight or tab._rolling_dispatchable_cids) and time.monotonic() < deadline:
                app.processEvents()
                time.sleep(0.01)
            _pump(40)

        def _make_png(rgb):
            buf = io.BytesIO()
            Image.new("RGB", (64, 64), rgb).save(buf, format="PNG")
            return "data:image/png;base64," + base64.b64encode(buf.getvalue()).decode("ascii")

        try:
            proj = "P_ROLLING"
            tab.model.add_tasks([
                {
                    "project_name": proj,
                    "stage": GPT_STAGE_ASSETS,
                    "name": f"roll_{i:02d}",
                    "prompt": f"rolling prompt {i}",
                    "size": "16:9",
                }
                for i in range(1, 25)  # 24 pending tasks
            ])
            tab._wave_cfg = {"wave_size": 4, "connect_timeout_sec": 60, "auto_close_wave": True}
            tab._wave_scope = "global_all"
            tab._wave_max_retry_rounds = 0
            tab._wave_user_stopped = False

            # 1) Start rolling pool with max_online=4 -> MUST launch EXACTLY 4 browsers (p1..p4)
            assert tab._start_wave_pass(profiles, pass_label="start rolling") is True
            _pump(60)
            assert tab._rolling_mode is True
            assert len(launched_log) == 4, f"Expected exactly 4 initial browsers, got {launched_log}"
            assert launched_log == [p["id"] for p in profiles[:4]]
            assert sched.rolling_active_count() == 4

            # 2) Browser #1 connects FIRST while #2/#3/#4 are still booting -> #1 MUST dispatch immediately without waiting!
            cid1 = bring_online(1, logged_in=True, page_ready=True)
            sched._poll_rolling_connections()
            _wait_prep()
            assert any(c == cid1 for c, _, _ in rpc_batches), "Browser #1 must dispatch immediately without waiting for #2/#3/#4!"
            b1_cid, b1_id, b1_tasks = next(x for x in rpc_batches if x[0] == cid1)
            assert len(b1_tasks) == 3

            # Bring #2, #3, #4 online
            cid2 = bring_online(2, logged_in=True, page_ready=True)
            cid3 = bring_online(3, logged_in=True, page_ready=True)
            cid4 = bring_online(4, logged_in=True, page_ready=True)
            sched._poll_rolling_connections()
            _wait_prep()
            assert len(tab._active_batches) == 4, f"All 4 browsers should be running concurrently, got {len(tab._active_batches)}"

            # 3) Browser #1 finishes all 3 images (3/3) -> ONLY #1 closes immediately & #5 launches immediately!
            for idx_img, pt in enumerate(b1_tasks):
                tab._on_hosted_event({
                    "client_id": cid1,
                    "type": "gpt_task_result",
                    "message": {
                        "batch_id": b1_id,
                        "task_id": pt["task_id"],
                        "request_id": f"rq1_{idx_img}",
                        "project_name": proj,
                        "stage": GPT_STAGE_ASSETS,
                        "slot_label": pt["slot_label"],
                        "images": [{"data_url": _make_png((10 + idx_img * 40, 80, 120))}],
                    },
                })
            tab._on_hosted_event({
                "client_id": cid1,
                "type": "gpt_batch_finished",
                "message": {"batch_id": b1_id, "done_count": 3, "fail_count": 0, "halted_by_anomaly": False},
            })
            _pump(60)
            assert closed_log == [profiles[0]["id"]], f"ONLY Browser #1 should have closed, got {closed_log}"
            assert profiles[4]["id"] in launched_log, "Browser #5 MUST immediately launch to keep max_online=4!"
            assert sched.rolling_active_count() == 4, f"Online slot count must stay 4, got {sched.rolling_active_count()}"
            assert len(tab._active_batches) == 3, "Browsers #2, #3, #4 must continue running untouched!"

            # 4) TWO browsers (#2 quota_exceeded + #3 finishes 3/3) finish -> BOTH close & #6, #7 launch immediately!
            _, b2_id, b2_tasks = next(x for x in rpc_batches if x[0] == cid2)
            _, b3_id, b3_tasks = next(x for x in rpc_batches if x[0] == cid3)
            tab._on_hosted_event({
                "client_id": cid2,
                "type": "gpt_account_anomaly",
                "message": {
                    "batch_id": b2_id,
                    "task_id": b2_tasks[0]["task_id"],
                    "reason": "quota_exceeded",
                    "message": "11:13 前还可生成 0 张图像",
                    "hard_stop": True,
                },
            })
            tab._on_hosted_event({
                "client_id": cid2,
                "type": "gpt_batch_finished",
                "message": {"batch_id": b2_id, "done_count": 0, "fail_count": 1, "halted_by_anomaly": True, "anomaly": {"reason": "quota_exceeded"}},
            })
            for idx_img, pt in enumerate(b3_tasks):
                tab._on_hosted_event({
                    "client_id": cid3,
                    "type": "gpt_task_result",
                    "message": {
                        "batch_id": b3_id,
                        "task_id": pt["task_id"],
                        "request_id": f"rq3_{idx_img}",
                        "project_name": proj,
                        "stage": GPT_STAGE_ASSETS,
                        "slot_label": pt["slot_label"],
                        "images": [{"data_url": _make_png((200, 30 + idx_img * 40, 90))}],
                    },
                })
            tab._on_hosted_event({
                "client_id": cid3,
                "type": "gpt_batch_finished",
                "message": {"batch_id": b3_id, "done_count": 3, "fail_count": 0, "halted_by_anomaly": False},
            })
            _pump(60)
            assert profiles[1]["id"] in closed_log and profiles[2]["id"] in closed_log
            assert profiles[5]["id"] in launched_log and profiles[6]["id"] in launched_log, "Browsers #6 and #7 must both launch immediately!"
            assert sched.rolling_active_count() == 4, f"Online slot count must stay 4, got {sched.rolling_active_count()}"

            # 5) Browser #4 completes 1/3 image then hits new_chat_failed -> MUST close immediately (ZERO re-dispatch loop!), NOT 18h cooldown, re-queued to tail, AND #8 launches!
            _, b4_id, b4_tasks = next(x for x in rpc_batches if x[0] == cid4)
            tab._on_hosted_event({
                "client_id": cid4,
                "type": "gpt_task_result",
                "message": {
                    "batch_id": b4_id,
                    "task_id": b4_tasks[0]["task_id"],
                    "request_id": "rq4_0",
                    "project_name": proj,
                    "stage": GPT_STAGE_ASSETS,
                    "slot_label": b4_tasks[0]["slot_label"],
                    "images": [{"data_url": _make_png((90, 210, 60))}],
                },
            })
            b4_dispatch_count_before = sum(1 for c, _, _ in rpc_batches if c == cid4)
            tab._on_hosted_event({
                "client_id": cid4,
                "type": "gpt_account_anomaly",
                "message": {
                    "batch_id": b4_id,
                    "task_id": b4_tasks[1]["task_id"],
                    "reason": "new_chat_failed",
                    "message": "未能切换到干净的新对话",
                    "hard_stop": True,
                },
            })
            tab._on_hosted_event({
                "client_id": cid4,
                "type": "gpt_batch_finished",
                "message": {"batch_id": b4_id, "done_count": 1, "fail_count": 1, "halted_by_anomaly": True, "anomaly": {"reason": "new_chat_failed"}},
            })
            _pump(80)
            assert profiles[3]["id"] in closed_log, "Browser #4 must close immediately on new_chat_failed!"
            assert sum(1 for c, _, _ in rpc_batches if c == cid4) == b4_dispatch_count_before, "MUST NEVER infinitely re-dispatch to dirty Browser #4!"
            assert tab.model.get_today_anomaly({"client_id": cid4, "instance_id": "FC-R04", "profile_id": profiles[3]["id"]}) is None, "new_chat_failed must NOT 18h-cooldown the account!"
            assert any(p["id"] == profiles[3]["id"] for p in sched._remaining_profiles), "Browser #4 still has 2/3 quota left and MUST be re-queued to tail for clean reopen!"
            assert profiles[7]["id"] in launched_log, "Browser #8 must immediately top up the freed slot!"
            assert tab.model.get_task(b4_tasks[1]["task_id"])["status"] == "pending"
            assert tab.model.get_task(b4_tasks[2]["task_id"])["status"] == "pending"

            # 6) Browser #5 connects as NOT logged in -> IMMEDIATELY closed & marked G 未登录 (zero stalling!)
            cid5 = bring_online(5, logged_in=False, page_ready=False)
            sched._poll_rolling_connections()
            _pump(60)
            assert profiles[4]["id"] in closed_log, "Not-logged-in Browser #5 must close immediately!"
            assert bm.is_gpt_not_logged_in(profiles[4]) is True

            # 7) Stop cleanly and ensure zero leaked leases
            tab.on_stop_run()
            _pump(40)
            assert tab._rolling_mode is False
            assert tab._wave_active is False
            assert not lease_mgr.get_all_leases(), f"Expected zero leaked leases on stop, got {lease_mgr.get_all_leases()}"
        finally:
            tab.cleanup()
            tab.close()

    print("PASS - Test 23: v1.9.11 single-browser sliding-window pool & new_chat_failed clean close-and-requeue")


def test_24_empty_slot_sync_assets_and_keyframes(app: QApplication):
    """看图返修补插片段 <-> GPT生图固定空位 双向联动（关键帧 + 资产库）：
    1) 关键帧看图台插入 01-加 / 02-加 -> 主表即时按 [01, 01-加, 02, 02-加, 03] 顺序出现「➕空位」，页签/体检栏/左侧大任务同步显示空位计数；
    2) 资产阶段（看图台 + 主表直接点击「➕ 插入空位」）精准插在锚点之间并顺延 slot_order，主表与看图台顺序 1:1 一致；
    3) 历史遗留 gpt_review_notes.json['inserts']（无对应任务）加载或 sync_insert_slots_to_tasks() 自动补全为空位；
    4) 「🚀 开始 / 🌐 分批」自动跳过尚待填词的空位，通过 update_task / add_tasks / MCP 原位填词后立即具备一键生图资格，出图后自动结项；
    5) 主表删占位同步清理 inserts（刷新不复活），看图台删+撤销同步移除与恢复 inserts 和任务占位。
    """
    from PyQt6.QtWidgets import QMessageBox
    from models.config_manager import ConfigManager
    from models.gpt_image_model import GPT_STAGE_ASSETS, GPT_STAGE_KEYFRAMES, GptImageModel
    from services.mcp_core import FlowCueMCPCore
    from services.plugin_server import PluginServer
    from views.gpt_image_review_dialog import GptImageReviewDialog
    from views.gpt_image_tab import GptImageTabWidget

    with tempfile.TemporaryDirectory() as tmp:
        d = Path(tmp)
        cm = ConfigManager(d / "ws")
        ps = PluginServer(port=0)
        gpt_root = d / "gpt_root"
        tab = GptImageTabWidget(ps, cm)
        orig_info = QMessageBox.information
        info_msgs: list[str] = []
        QMessageBox.information = lambda _p, title, text, *a, **k: (info_msgs.append(f"{title}:{text}"), QMessageBox.StandardButton.Ok)[1]
        try:
            tab.model.set_projects_root_dir(gpt_root)
            pname = "T00099-EmptySlotSync"

            # Seed 2 assets & 3 keyframes, all generated with PNGs on disk
            a_tasks = tab.model.add_tasks([
                {"project_name": pname, "stage": GPT_STAGE_ASSETS, "name": "C1_主角", "prompt": "hero 4-grid", "size": "16:9"},
                {"project_name": pname, "stage": GPT_STAGE_ASSETS, "name": "S1_教堂", "prompt": "church bg", "size": "9:16"},
            ])
            k_tasks = tab.model.add_tasks([
                {"project_name": pname, "stage": GPT_STAGE_KEYFRAMES, "name": "01", "prompt": "kf1", "size": "9:16"},
                {"project_name": pname, "stage": GPT_STAGE_KEYFRAMES, "name": "02", "prompt": "kf2", "size": "9:16"},
                {"project_name": pname, "stage": GPT_STAGE_KEYFRAMES, "name": "03", "prompt": "kf3", "size": "9:16"},
            ])
            for t in a_tasks:
                tab.model.save_generated_images(t["id"], [_data_url_png((40, 120, 80))])
            for t in k_tasks:
                tab.model.save_generated_images(t["id"], [_data_url_png((80, 40, 160))])

            tab._current_project_name = pname
            tab._current_stage = GPT_STAGE_KEYFRAMES
            tab.stage_tab_bar.setCurrentIndex(1)
            tab.refresh_all()
            app.processEvents()

            # 1) Insert two bridge keyframes in Review Dialog (`01-加` and `02-加`)
            rev = GptImageReviewDialog(tab.model, initial_project=pname, initial_stage=GPT_STAGE_KEYFRAMES, parent=tab)
            k01_entry = next(e for e in rev._cur_entries if e["slot_label"] == "01")
            k02_entry = next(e for e in rev._cur_entries if e["slot_label"] == "02")
            ins_kf1 = rev.insert_slot_after_entry(k01_entry["entry_key"])
            rev.txt_note.setPlainText("主角抬头看向陡坡上方")
            rev.save_current_note()
            ins_kf2 = rev.insert_slot_after_entry(k02_entry["entry_key"])
            rev.txt_note.setPlainText("特写手抓住岩缝")
            rev.save_current_note()
            assert ins_kf1 and ins_kf1["slot_name"] == "01-加" and ins_kf1.get("task_id")
            assert ins_kf2 and ins_kf2["slot_name"] == "02-加" and ins_kf2.get("task_id")
            assert [e["slot_label"] for e in rev._cur_entries] == ["01", "01-加", "02", "02-加", "03"]
            rev.accept()

            # Main table MUST show all 5 slots in exact order with 2 empty slots!
            tab.refresh_all()
            app.processEvents()
            kf_names = [tab.tbl_tasks.item(r, 3).text().replace("➕ ", "") for r in range(tab.tbl_tasks.rowCount())]
            assert kf_names == ["01", "01-加", "02", "02-加", "03"], f"Expected ordered keyframes with empty slots, got {kf_names}"
            assert "➕空位" in tab.tbl_tasks.item(1, 2).text()
            assert "空位 (待写词)" in tab.tbl_tasks.item(1, 7).text()
            assert "主角抬头看向陡坡上方" in tab.tbl_tasks.item(1, 6).text()
            assert "3/5" in tab.stage_tab_bar.tabText(1) and "➕2空位" in tab.stage_tab_bar.tabText(1)
            assert "固定占位 5" in tab.lbl_slot_audit.text() and "空位待写词 2" in tab.lbl_slot_audit.text()

            # Empty-slot filter shows strictly the 2 unfilled slots
            idx_ep = tab.combo_slot_status_filter.findData("empty_prompt")
            assert idx_ep >= 0
            tab.combo_slot_status_filter.setCurrentIndex(idx_ep)
            app.processEvents()
            assert tab.tbl_tasks.rowCount() == 2
            tab.combo_slot_status_filter.setCurrentIndex(0)
            app.processEvents()

            # Left project summary marks incomplete & shows ➕2空位
            sums = {s["project_name"]: s for s in tab.model.list_projects_summary()}
            assert sums[pname]["total_empty_prompt"] == 2
            assert sums[pname]["total_inserts"] == 2
            assert sums[pname]["is_completed"] is False
            p_txt = tab.list_projects.item(0).text()
            assert "➕2空位" in p_txt

            # 2) Dispatch guard skips blank empty slots (never dispatches empty prompt!)
            tab.combo_run_scope.setCurrentIndex(tab.combo_run_scope.findData("current_stage"))
            assert tab._pending_tasks_for_scope("current_stage") == []
            assert len(tab._empty_prompt_tasks_for_scope("current_stage")) == 2
            assert tab.on_start_run() == 0
            assert any("空位尚待填写描述词" in m for m in info_msgs)

            # 3) Fill prompt via add_tasks (01-加) & update_task (02-加) -> in-place, ready for 1-click gen!
            mcp = FlowCueMCPCore(cm.workspace_dir, notify_ui=False)
            notes_res = mcp.get_gpt_image_review_notes(project_name=pname, stage=GPT_STAGE_KEYFRAMES)
            assert notes_res["insert_count"] == 2
            assert notes_res["count"] == 2
            assert all(x.get("task_id") for x in notes_res["inserts"])

            t_filled1 = tab.model.add_tasks([{
                "project_name": pname,
                "stage": GPT_STAGE_KEYFRAMES,
                "name": "01-加",
                "output_filename": "01-加",
                "prompt": "close-up looking up cliff edge",
                "size": "9:16",
            }])[0]
            assert t_filled1["id"] == ins_kf1["task_id"]
            assert t_filled1["is_insert_slot"] is False

            t_filled2 = tab.model.update_task(ins_kf2["task_id"], prompt="hands gripping mossy rock wall")
            assert t_filled2 is not None and t_filled2["is_insert_slot"] is False

            ready_pending = tab._pending_tasks_for_scope("current_stage")
            assert {t["id"] for t in ready_pending} == {ins_kf1["task_id"], ins_kf2["task_id"]}
            assert mcp.get_gpt_image_review_notes(project_name=pname, stage=GPT_STAGE_KEYFRAMES)["insert_count"] == 0

            # Generate image for 01-加 -> saved as 01-加.png and status=success
            out_01a = tab.model.save_generated_images(ins_kf1["task_id"], [_data_url_png((200, 180, 60))])
            assert [Path(x).name for x in out_01a] == ["01-加.png"]

            # 4) Assets stage: insert from BOTH tab.on_insert_empty_slot & GptImageReviewDialog between C1_主角 and S1_教堂
            tab.stage_tab_bar.setCurrentIndex(0)
            app.processEvents()
            ins_asset = tab.on_insert_empty_slot(anchor_row=0, before=False)
            assert ins_asset is not None and ins_asset.get("task_id")
            tab.model.update_review_insert_slot(pname, ins_asset["insert_id"], note="新增角色母亲四宫格")
            tab.refresh_all()
            app.processEvents()

            asset_names = [tab.tbl_tasks.item(r, 3).text().replace("➕ ", "") for r in range(tab.tbl_tasks.rowCount())]
            assert asset_names == ["C1_主角", ins_asset["slot_name"], "S1_教堂"], f"Asset insert order mismatch: {asset_names}"
            assert "新增角色母亲四宫格" in tab.tbl_tasks.item(1, 6).text()

            # Review Dialog shows assets in exact same 1:1 order
            rev_a = GptImageReviewDialog(tab.model, initial_project=pname, initial_stage=GPT_STAGE_ASSETS, parent=tab)
            assert [e["slot_label"] for e in rev_a._cur_entries] == ["C1_主角", ins_asset["slot_name"], "S1_教堂"]

            # Delete & Undo insert slot in Review Dialog keeps both review_notes and tasks in sync
            ins_entry_key = f"insert::{ins_asset['insert_id']}"
            rev_a._selected_key = ins_entry_key
            assert rev_a.delete_selected_slot() is True
            assert tab.model.get_task_by_id(ins_asset["task_id"]) is None
            assert len(tab.model.list_review_inserts(pname, stage=GPT_STAGE_ASSETS)) == 0
            assert rev_a.undo_last_delete() is True
            assert tab.model.get_task_by_id(ins_asset["task_id"]) is not None
            assert len(tab.model.list_review_inserts(pname, stage=GPT_STAGE_ASSETS)) == 1
            rev_a.close()

            # Deleting from main tab removes insert record cleanly so sync_disk_slots won't resurrect it
            tab.model.delete_tasks([ins_asset["task_id"]], mode="ids")
            assert len(tab.model.list_review_inserts(pname, stage=GPT_STAGE_ASSETS)) == 0
            tab.model.sync_disk_slots(pname)
            assert tab.model.get_task_by_id(ins_asset["task_id"]) is None

            # 5) Legacy backfill: pre-existing inserts in gpt_review_notes.json without tasks auto-materialize on load()!
            rnotes_p = gpt_root / pname / "gpt_review_notes.json"
            rdata = json.loads(rnotes_p.read_text(encoding="utf-8"))
            rdata.setdefault("inserts", []).append({
                "insert_id": "ins_legacy99",
                "stage": GPT_STAGE_KEYFRAMES,
                "slot_name": "03-加",
                "output_filename": "03-加",
                "after_name": "03",
                "before_name": "",
                "note": "历史项目遗留补插空位",
            })
            rnotes_p.write_text(json.dumps(rdata, ensure_ascii=False, indent=2), encoding="utf-8")

            m_reload = GptImageModel(cm.workspace_dir)
            legacy_task = next(
                (
                    t for t in m_reload.tasks
                    if t.get("project_name") == pname and m_reload.get_task_slot_label(t) == "03-加"
                ),
                None,
            )
            assert legacy_task is not None, "Pre-existing review_notes inserts must auto-materialize on model load!"
            assert legacy_task["is_insert_slot"] is True
            assert legacy_task["insert_note"] == "历史项目遗留补插空位"
        finally:
            QMessageBox.information = orig_info
            tab.cleanup()
            tab.close()
            ps.stop()

    print("PASS - Test 24: bidirectional empty-slot sync for both assets & keyframes, backfill, dispatch guard & undo")


def main():
    app = QApplication.instance() or QApplication(sys.argv)
    test_1_collage_and_prompt_builder()
    test_2_model_table_import_multi_image_save_and_daily_anomaly()
    test_3_browser_manager_plugin_server_and_gpt_tab(app)
    test_4_batched_parallel_dispatch_and_disconnect_cleanup(app)
    test_5_project_two_stage_review_and_rework(app)
    test_6_five_subdirs_root_switch_and_disk_stage_view(app)
    test_7_v161_status_dots_zoom_cooldown_and_smart_wave(app)
    test_8_v162_rework_regenerated_badges_and_filters(app)
    test_9_v163_wave_multi_task_global_60_fair_and_daily_quota(app)
    test_10_v166_gpt_project_story_video_stage_badge(app)
    test_11_v1612_consecutive_failure_threshold_and_wave_settings_persistence(app)
    test_12_v1613_cooldown_clear_sync_pro_unlimited_settings_dialog_and_auto_retry(app)
    test_13_v1614_guardrail_skip_delete_key_undo_and_between_card_insert_slots(app)
    test_14_v1615_unified_stop_button_for_global_and_wave_mode(app)
    test_15_v1616_numeric_keyframes_slots_carousel_and_completed_archive(app)
    test_16_project_general_review_note(app)
    test_17_gpt_webp_auto_converted_to_true_png()
    test_18_gpt_zero_image_cooldown_and_not_logged_in_skip_and_tagging(app)
    test_19_fixed_slot_manifest_duplicates_orphan_audit_and_allocation_plan(app)
    test_20_anti_cross_task_keyframe_naming_ownership_and_sha256_guard(app)
    test_21_v183_file_attachment_limit_cooldown_and_auto_switch_next_account(app)
    test_22_v197_gpt_result_ack_idempotent_retry_watchdog_rescue_and_ext_sync(app)
    test_23_v1911_single_browser_rolling_pool_and_new_chat_recovery(app)
    test_24_empty_slot_sync_assets_and_keyframes(app)
    print("\nALL GPT IMAGE MODULE TESTS PASSED.")


if __name__ == "__main__":
    main()
