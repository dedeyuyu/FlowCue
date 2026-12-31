# -*- coding: utf-8 -*-
"""Regression tests for the 5 fixes in this batch:
1. Global no-wheel guard prevents QComboBox & QAbstractSpinBox wheel changes while forwarding wheel scroll to parent QScrollArea / QTableWidget.
2. FFmpeg-backed video first-frame + metadata extractor (shared disk cache + cv2-unavailable fallback + black-frame retry).
3. StoryReviewWidget uses non-native _StoryVideoSinkWidget (QVideoSink), keeps constant 2px card/preview borders, avoids redundant _load_video_file in segments mode, and renders inspector buttons without right-edge clipping.
4. Switching away from / back to StoryVideoTabWidget resets 「审核与成片播放」 (Tab 2) back to 「分镜与提示词」 (Tab 0) silently.
5. Muse 「一键下载已出片」 deduplication: skips untracked local-existing untouched clips, skips already-downloaded URLs (even with query-param noise or renamed segment key or reverted K-col link), catches real rework/N-col updates & local rework flags, supports skip_if_same and mark_muse_segments_synced, and never collides across two live segments.
"""
from __future__ import annotations

import os
import subprocess
import sys
import tempfile
import time
from pathlib import Path
from unittest.mock import MagicMock, patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from PyQt6.QtCore import QPoint, QPointF, Qt
from PyQt6.QtGui import QWheelEvent
from PyQt6.QtWidgets import (
    QApplication,
    QComboBox,
    QLabel,
    QScrollArea,
    QSpinBox,
    QTabWidget,
    QTableWidget,
    QVBoxLayout,
    QWidget,
)


def _app() -> QApplication:
    return QApplication.instance() or QApplication([])


def _wheel_event(widget: QWidget, delta_y: int = -120) -> QWheelEvent:
    lpos = QPointF(max(1, widget.width() // 2), max(1, widget.height() // 2))
    gpos = QPointF(widget.mapToGlobal(lpos.toPoint()))
    return QWheelEvent(
        lpos,
        gpos,
        QPoint(0, 0),
        QPoint(0, delta_y),
        Qt.MouseButton.NoButton,
        Qt.KeyboardModifier.NoModifier,
        Qt.ScrollPhase.NoScrollPhase,
        False,
    )


def test_1_global_no_wheel_guard_and_scroll_forwarding():
    from views.project_detail.common import NoWheelComboBox
    from views.project_detail_widget import ProjectDetailWidget
    from views.ui_widgets import install_global_no_wheel_filter

    app = _app()
    f1 = install_global_no_wheel_filter(app)
    f2 = install_global_no_wheel_filter(app)
    assert f1 is not None and f1 is f2, "Filter install must be idempotent"

    # Scroll area containing a plain QComboBox, editable QComboBox, and QSpinBox
    sa = QScrollArea()
    sa.resize(300, 200)
    inner = QWidget()
    inner.resize(280, 900)
    lay = QVBoxLayout(inner)
    combo = QComboBox(inner)
    combo.addItems(["A", "B", "C", "D"])
    combo.setCurrentIndex(1)
    lay.addWidget(combo)

    ecombo = QComboBox(inner)
    ecombo.setEditable(True)
    ecombo.addItems(["X", "Y", "Z"])
    ecombo.setCurrentIndex(0)
    lay.addWidget(ecombo)

    spin = QSpinBox(inner)
    spin.setRange(0, 100)
    spin.setValue(42)
    lay.addWidget(spin)

    spacer = QLabel("tall")
    spacer.setFixedHeight(750)
    lay.addWidget(spacer)
    sa.setWidget(inner)
    sa.show()
    app.processEvents()

    assert sa.verticalScrollBar().maximum() > 0
    assert sa.verticalScrollBar().value() == 0

    # Wheel over plain QComboBox (unfocused and focused): MUST NOT change index, MUST forward scroll to QScrollArea
    QApplication.sendEvent(combo, _wheel_event(combo, -120))
    combo.setFocus()
    QApplication.sendEvent(combo, _wheel_event(combo, -120))
    app.processEvents()
    assert combo.currentIndex() == 1, f"QComboBox changed on wheel: {combo.currentIndex()}"
    assert sa.verticalScrollBar().value() > 0, "Wheel event should scroll parent QScrollArea"

    # Wheel over editable QComboBox's inner lineEdit: MUST NOT change index
    QApplication.sendEvent(ecombo.lineEdit(), _wheel_event(ecombo.lineEdit(), -120))
    assert ecombo.currentIndex() == 0

    # Wheel over QSpinBox & its lineEdit: MUST NOT change value
    QApplication.sendEvent(spin, _wheel_event(spin, 120))
    QApplication.sendEvent(spin.lineEdit(), _wheel_event(spin.lineEdit(), -120))
    assert spin.value() == 42

    # Wheel over QComboBox inside a QTableWidget cell: MUST NOT change index & MUST scroll table
    tbl = QTableWidget(30, 1)
    tbl.resize(260, 160)
    cell_cb = QComboBox()
    cell_cb.addItems(["Muse", "Flow", "PixVerse"])
    cell_cb.setCurrentIndex(0)
    tbl.setCellWidget(0, 0, cell_cb)
    tbl.show()
    app.processEvents()
    assert tbl.verticalScrollBar().maximum() > 0
    QApplication.sendEvent(cell_cb, _wheel_event(cell_cb, -120))
    app.processEvents()
    assert cell_cb.currentIndex() == 0
    assert tbl.verticalScrollBar().value() > 0

    # Wheel inside an OPEN QComboBox popup viewport MUST still scroll the popup list
    big_cb = QComboBox()
    big_cb.addItems([f"Item {i}" for i in range(40)])
    big_cb.setMaxVisibleItems(6)
    big_cb.show()
    big_cb.showPopup()
    app.processEvents()
    popup_vp = big_cb.view().viewport()
    if big_cb.view().verticalScrollBar().maximum() > 0:
        QApplication.sendEvent(popup_vp, _wheel_event(popup_vp, -240))
        app.processEvents()
        assert big_cb.view().verticalScrollBar().value() > 0, "Open dropdown popup must remain scrollable"
    big_cb.hidePopup()

    # Standalone ProjectDetailWidget combo_templates & combo_motions are NoWheelComboBox
    pdw = ProjectDetailWidget()
    assert isinstance(pdw.combo_templates, NoWheelComboBox)
    assert isinstance(pdw.combo_motions, NoWheelComboBox)
    pdw.close()

    sa.close()
    tbl.close()
    big_cb.close()
    print("PASS - Test 1: Global no-wheel guard, scroll forwarding, open popup scroll & NoWheelComboBox")


def test_2_video_first_frame_ffmpeg_fallback_and_disk_cache():
    from services.ffmpeg_helper import FFmpegHelper
    from services.thumb_cache import (
        extract_video_first_frame_and_meta,
        set_disk_cache_dir,
        video_cover_cache_key,
    )

    _app()
    ffmpeg = FFmpegHelper.get_ffmpeg_path()
    assert ffmpeg and Path(ffmpeg).is_file(), f"FFmpeg must exist for test: {ffmpeg}"

    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        cache_dir = root / "cache"
        set_disk_cache_dir(cache_dir)
        try:
            # Generate a 1.5s 180x320 colorful portrait MP4 with Chinese filename
            mp4 = root / "测试分镜_01.mp4"
            r = subprocess.run(
                [
                    ffmpeg, "-hide_banner", "-loglevel", "error", "-y",
                    "-f", "lavfi", "-i", "testsrc=size=180x320:rate=10:duration=1.5",
                    "-c:v", "libx264", "-pix_fmt", "yuv420p", str(mp4),
                ],
                capture_output=True, text=True, timeout=20,
            )
            assert r.returncode == 0 and mp4.is_file(), r.stderr
            ck = video_cover_cache_key(mp4)
            assert ck is not None

            # Force Path B (FFmpeg) by blocking cv2 import
            with patch.dict(sys.modules, {"cv2": None}):
                qimg, meta = extract_video_first_frame_and_meta(mp4, cache_key=ck)
            assert qimg is not None and not qimg.isNull(), "FFmpeg fallback must decode first frame when cv2 is unavailable"
            assert meta["width"] == 180 and meta["height"] == 320, meta
            assert 1.2 <= meta["duration"] <= 1.8, meta
            assert list(cache_dir.glob("vr_hd2_*.jpg")), "Must persist L2 JPEG cover cache"
            assert list(cache_dir.glob("vr_hd2_*.json")), "Must persist L2 metadata JSON cache"

            # Second call hits L2 disk cache even with both cv2 and FFmpeg disabled!
            with patch.dict(sys.modules, {"cv2": None}), patch.object(FFmpegHelper, "get_ffmpeg_path", return_value=""):
                qimg2, meta2 = extract_video_first_frame_and_meta(mp4, cache_key=ck)
            assert qimg2 is not None and not qimg2.isNull(), "Disk cache hit must work offline"
            assert meta2["width"] == 180 and meta2["height"] == 320
        finally:
            set_disk_cache_dir(None)
    print("PASS - Test 2: FFmpeg first-frame/meta fallback (Unicode path) & L2 disk cache")


def test_3_story_review_sink_widget_and_default_tab_reset():
    from models.config_manager import ConfigManager
    from services.ffmpeg_helper import FFmpegHelper
    from services.thumb_cache import set_disk_cache_dir
    from views.main_window import MainWindow
    from views.story_quick_review_cards import _StoryVideoSinkWidget
    from views.story_video_tab import StoryVideoTabWidget

    app = _app()
    ffmpeg = FFmpegHelper.get_ffmpeg_path()
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        set_disk_cache_dir(root / "tcache")
        try:
            sroot = root / "stories"
            pdir = sroot / "01_SinkTestStory"
            vdir = pdir / "videos"
            vdir.mkdir(parents=True)
            sd1 = pdir / "01_SEG01_10s_测试"
            sd1.mkdir(parents=True)
            (sd1 / "prompt.txt").write_text("Test prompt 1", encoding="utf-8")
            mp4 = vdir / f"{sd1.name}.mp4"
            subprocess.run(
                [
                    ffmpeg, "-hide_banner", "-loglevel", "error", "-y",
                    "-f", "lavfi", "-i", "testsrc2=size=360x640:rate=15:duration=2.0",
                    "-c:v", "libx264", "-crf", "12", "-pix_fmt", "yuv420p", str(mp4),
                ],
                check=True, capture_output=True, timeout=20,
            )
            assert mp4.stat().st_size >= 10240, mp4.stat().st_size

            cm = ConfigManager(root)
            cm.story_root_dir = str(sroot)
            ps = MagicMock()
            ps.get_connected_clients.return_value = []
            mw = MagicMock()
            mw.browser_manager_model = MagicMock()
            mw.browser_manager_tab = MagicMock()

            tab = StoryVideoTabWidget(ps, cm, mw)
            tab.resize(1180, 760)
            tab.reload_story_projects()
            app.processEvents()

            rw = tab.review_widget
            assert tab.right_tabs.currentIndex() == 0
            assert rw.has_pending_project() is True
            assert rw.quick_scroll_area.verticalScrollBarPolicy() == Qt.ScrollBarPolicy.ScrollBarAlwaysOn

            # Switch to review tab -> builds card & extracts thumbnail even with cv2=None
            with patch.dict(sys.modules, {"cv2": None}):
                tab.right_tabs.setCurrentWidget(rw)
                deadline = time.monotonic() + 5.0
                while time.monotonic() < deadline:
                    app.processEvents()
                    if not rw._card_build_active and len(rw._cards) == 1 and rw._cards[0]._thumb_pix is not None:
                        break
                    time.sleep(0.02)

            assert len(rw._cards) == 1
            assert rw._cards[0].has_video is True
            assert rw._cards[0]._thumb_pix is not None and not rw._cards[0]._thumb_pix.isNull(), "Card #1 must display real first-frame thumbnail"
            assert "360×640" in rw._cards[0].lbl_meta.text(), rw._cards[0].lbl_meta.text()

            # Hover player uses non-native _StoryVideoSinkWidget (no Win32 HWND)
            rw._ensure_hover_player()
            assert isinstance(rw._hover_video_widget, _StoryVideoSinkWidget)
            assert not rw._hover_video_widget.testAttribute(Qt.WidgetAttribute.WA_NativeWindow)

            # Constant 2px border width across hover & selection states
            card = rw._cards[0]
            for zone in ("", "row_blank", "video", "locked"):
                card.set_hover_play_state(zone, 2.0, False)
                assert "border: 2px" in card.preview_stack.styleSheet(), (zone, card.preview_stack.styleSheet())
            for sel in (False, True):
                card.set_selected(sel)
                assert "border: 2px" in card.styleSheet(), (sel, card.styleSheet())

            # Leaving 故事视频 -> reset_review_tab_to_segments returns to Tab 0 silently
            assert tab.right_tabs.currentWidget() is rw
            assert tab.reset_review_tab_to_segments() is True
            assert tab.right_tabs.currentIndex() == 0
            assert tab.reset_review_tab_to_segments() is False  # idempotent when already on Tab 0

            # Leaving Tab 1 (多引擎托管) is NOT reset
            tab.right_tabs.setCurrentIndex(1)
            assert tab.reset_review_tab_to_segments() is False
            assert tab.right_tabs.currentIndex() == 1

            tab.cleanup()
            tab.close()

            # Verify MainWindow real main_tab_widget switching resets StoryVideo tab 2 -> 0 AND keeps minWidth <= 1100
            os.environ["FLOWCUE_DISABLE_MCP_BRIDGE"] = "1"
            win_root = root / "mw"
            win_root.mkdir()
            ws_data = win_root / "ws_data"
            ws_data.mkdir()
            cm_win = ConfigManager(win_root)
            cm_win.base_path = str(ws_data)
            cm_win.save()
            with patch("PyQt6.QtWidgets.QMessageBox.information"), patch("PyQt6.QtWidgets.QMessageBox.warning"):
                win = MainWindow(str(win_root))
                try:
                    win.resize(1280, 780)
                    sv = win.story_video_tab
                    sv.right_tabs.setCurrentWidget(sv.review_widget)
                    win.main_tab_widget.setCurrentWidget(sv)
                    app.processEvents()
                    assert sv.right_tabs.currentIndex() == 0, "Entering 故事视频 from another page must reset review tab to Tab 0"
                    sv.right_tabs.setCurrentWidget(sv.review_widget)
                    assert sv.right_tabs.currentWidget() is sv.review_widget
                    win.main_tab_widget.setCurrentWidget(win.workspace_pages[0])
                    app.processEvents()
                    assert sv.right_tabs.currentIndex() == 0, "Leaving 故事视频 to 项目管理 must reset review tab to Tab 0"
                    min_w = win.minimumSizeHint().width()
                    print(f"  [MainWindow] minimumSizeHint width={min_w}")
                    assert min_w <= 1100, f"MainWindow minWidth regressed: {min_w}"
                    sv.cleanup()
                finally:
                    win.close()
        finally:
            set_disk_cache_dir(None)
    print("PASS - Test 3: _StoryVideoSinkWidget, FFmpeg card thumb, 2px stable borders & default tab reset")


def test_4_muse_download_deduplication_and_rework_safety():
    from models.story_edit_notes import load_project_edit_notes, save_project_edit_notes, set_segment_note
    from models.story_project_model import STORY_PLATFORM_MUSE
    from services.muse_sheet_service import (
        MIN_VALID_VIDEO_BYTES,
        compute_project_muse_status,
        download_muse_segment_video,
        mark_muse_segments_synced,
        summarize_muse_projects,
    )

    _app()
    payload = b"\x00\x00\x00\x18ftypmp42" + b"Z" * MIN_VALID_VIDEO_BYTES

    def _row(tid, proj, status, video="", rework="", rnd=1, row_num=2):
        from services.ref_video_downloader import extract_gdrive_file_id
        eff = rework or video
        return {
            "row_number": row_num,
            "task_id": tid,
            "project_name": proj,
            "segment_name": "",
            "round": rnd,
            "status_raw": status,
            "status": "done" if eff else "pending",
            "orig_video_url": video,
            "rework_video_url": rework,
            "video_url": eff,
            "video_file_id": extract_gdrive_file_id(eff) if eff else "",
            "assignee": "Muse-01",
            "updated_at": "2026-12-17",
            "qc_status": "",
            "fail_note": "",
            "edit_memo": "",
        }

    with tempfile.TemporaryDirectory() as tmp:
        pdir = Path(tmp) / "T89"
        vdir = pdir / "videos"
        vdir.mkdir(parents=True)
        for name in ("EP01_SEG01", "EP01_SEG02", "EP01_SEG03", "EP01_SEG04"):
            (vdir / f"{name}.mp4").write_bytes(payload)

        proj = {
            "name": "T89",
            "dir": str(pdir),
            "meta": {"task_id": "T89"},
            "segments": [
                {"index": 1, "name": "EP01_SEG01", "clean_stem": "EP01_SEG01", "platform": STORY_PLATFORM_MUSE, "completed": True, "video_path": str(vdir / "EP01_SEG01.mp4"), "target_video_path": str(vdir / "EP01_SEG01.mp4")},
                {"index": 2, "name": "EP01_SEG02", "clean_stem": "EP01_SEG02", "platform": STORY_PLATFORM_MUSE, "completed": True, "video_path": str(vdir / "EP01_SEG02.mp4"), "target_video_path": str(vdir / "EP01_SEG02.mp4")},
                {"index": 3, "name": "EP01_SEG03", "clean_stem": "EP01_SEG03", "platform": STORY_PLATFORM_MUSE, "completed": True, "video_path": str(vdir / "EP01_SEG03.mp4"), "target_video_path": str(vdir / "EP01_SEG03.mp4")},
                {"index": 4, "name": "EP01_SEG04", "clean_stem": "EP01_SEG04", "platform": STORY_PLATFORM_MUSE, "completed": False, "video_path": "", "target_video_path": str(vdir / "EP01_SEG04_missing.mp4")},
            ],
        }
        # Mark SEG03 locally as rework in edit_notes.json
        notes = load_project_edit_notes(pdir, "T89")
        set_segment_note(notes, "EP01_SEG03", note_mode="rework", rework_note="重做")
        save_project_edit_notes(pdir, notes)

        rows = [
            _row("01-T89", "T89", "已完成", video="https://drive.google.com/file/d/1OLD_SEG01_AAA/view?usp=sharing", row_num=2),
            _row("02-T89", "T89", "已修改", video="https://drive.google.com/file/d/1OLD_SEG02_AAA/view", rework="https://drive.google.com/file/d/1NEW_SEG02_BBB/view", row_num=3),
            _row("03-T89", "T89", "已完成", video="https://drive.google.com/file/d/1OLD_SEG03_AAA/view", row_num=4),
            _row("04-T89", "T89", "已完成", video="https://drive.google.com/file/d/1OLD_SEG04_AAA/view", row_num=5),
        ]

        # 1) Legacy untracked project: SEG01 untouched -> local_done (SKIP!), SEG02 has sheet rework signal -> untracked_rework,
        #    SEG03 is locally marked rework while sheet still has plain R1 -> local_rework (DO NOT re-download old R1!),
        #    SEG04 missing (not rework) -> missing_local
        smap = compute_project_muse_status(proj, rows)
        assert smap["EP01_SEG01"]["ui_state"] == "local_done", smap["EP01_SEG01"]
        assert smap["EP01_SEG02"]["ui_state"] == "ready_to_download" and smap["EP01_SEG02"]["download_reason"] == "untracked_rework"
        assert smap["EP01_SEG03"]["ui_state"] == "local_rework", smap["EP01_SEG03"]
        assert smap["EP01_SEG04"]["ui_state"] == "ready_to_download" and smap["EP01_SEG04"]["download_reason"] == "missing_local"
        sum_c = summarize_muse_projects([proj], rows)
        assert sum_c["ready_to_download"] == 2 and sum_c["local_rework"] == 1

        # 2) mark_muse_segments_synced records SEG03's old R1; because edit_notes still says rework, it stays local_rework (never ready_to_download)
        cnt = mark_muse_segments_synced(pdir, [{
            "segment_name": "EP01_SEG03",
            "video_url": "https://drive.google.com/file/d/1OLD_SEG03_AAA/view?usp=drive_link",
            "task_id": "03-T89",
            "round": 1,
        }])
        assert cnt == 1
        smap2 = compute_project_muse_status(proj, rows)
        assert smap2["EP01_SEG03"]["ui_state"] == "local_rework", smap2["EP01_SEG03"]

        # 3) download_muse_segment_video records known_file_ids/urls; skip_if_same skips zero-byte re-download even with query-param variant
        dl_calls = []
        def _fake_dl(_u, tmp_d: Path):
            dl_calls.append(_u)
            f = tmp_d / "v.mp4"
            f.write_bytes(payload)
            return f, ""
        res_skip = download_muse_segment_video(
            pdir, proj["segments"][2],
            "https://drive.google.com/file/d/1OLD_SEG03_AAA/view?usp=sharing&authuser=0",
            task_id="03-T89", skip_if_same=True, downloader_fn=_fake_dl,
            probe_fn=lambda _p: {"valid": True, "duration": 10.0, "width": 720, "height": 1280},
        )
        assert res_skip["ok"] is True and res_skip.get("skipped") is True and len(dl_calls) == 0

        # 4) Two live segments accidentally sharing a pasted URL MUST NOT collide in tracker!
        proj["segments"].append({
            "index": 5, "name": "EP01_SEG05", "clean_stem": "EP01_SEG05",
            "platform": STORY_PLATFORM_MUSE, "completed": True,
            "video_path": str(vdir / "EP01_SEG01.mp4"), "target_video_path": str(vdir / "EP01_SEG05.mp4"),
        })
        rows.append(_row("05-T89", "T89", "已修改", rework="https://drive.google.com/file/d/1OLD_SEG03_AAA/view", row_num=6))
        smap3 = compute_project_muse_status(proj, rows)
        assert smap3["EP01_SEG05"]["ui_state"] == "ready_to_download", "Live SEG05 must not match live SEG03 tracker entry"

        # 5) Once SEG02 downloads v2, reverting to a previously tracked v1 stays skipped if v1 is in known_file_ids
        r_v1 = download_muse_segment_video(
            pdir, proj["segments"][1], "https://drive.google.com/file/d/1OLD_SEG02_AAA/view",
            task_id="02-T89", downloader_fn=_fake_dl,
            probe_fn=lambda _p: {"valid": True, "duration": 10.0, "width": 720, "height": 1280},
        )
        assert r_v1["ok"] is True
        r_v2 = download_muse_segment_video(
            pdir, proj["segments"][1], "https://drive.google.com/file/d/1NEW_SEG02_BBB/view",
            task_id="02-T89", downloader_fn=_fake_dl,
            probe_fn=lambda _p: {"valid": True, "duration": 10.0, "width": 720, "height": 1280},
        )
        assert r_v2["ok"] is True and len(dl_calls) == 2
        assert compute_project_muse_status(proj, rows)["EP01_SEG02"]["ui_state"] == "downloaded"
        # Reverting sheet to v1 still matches known_file_ids
        rows_rev = [r for r in rows if r["task_id"] != "02-T89"] + [_row("02-T89", "T89", "已完成", video="https://drive.google.com/file/d/1OLD_SEG02_AAA/view", row_num=3)]
        assert compute_project_muse_status(proj, rows_rev)["EP01_SEG02"]["ui_state"] == "downloaded"

    print("PASS - Test 4: Muse download deduplication, legacy untracked skip, mark_synced & non-collision")


def main():
    test_1_global_no_wheel_guard_and_scroll_forwarding()
    test_2_video_first_frame_ffmpeg_fallback_and_disk_cache()
    test_3_story_review_sink_widget_and_default_tab_reset()
    test_4_muse_download_deduplication_and_rework_safety()
    print("\nALL V2121 FIX TESTS PASSED.")


if __name__ == "__main__":
    main()
