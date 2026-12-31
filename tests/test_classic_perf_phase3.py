# -*- coding: utf-8 -*-
"""
Unit tests for FlowCue Classic 2.1.47 Phase 3 Performance Optimizations:
  1. story_edit_notes: mtime+size cache hit, deepcopy isolation, invalidation on save
  2. story_project_model: scan_story_project single-pass segment & O(1) videos/ lookup
  3. quick_review_store: fast-path save_suite_review_updates + single-scan discover/collect
  4. story_quick_review_cards + story_review_widget: 33fps sink throttle + non-blocking release_media
  5. gpt_image_review_dialog: bucketed zoom dimensions + batch_dir_cache in reload_all()
  6. visual_review_tab: debounced txt_search + scoped reload_review_states_from_disk
"""
from __future__ import annotations

import io
import os
import sys
import time
from pathlib import Path
from unittest.mock import MagicMock, patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
os.environ.setdefault("FLOWCUE_DISABLE_MCP_BRIDGE", "1")

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from PIL import Image
from PyQt6.QtGui import QImage
from PyQt6.QtWidgets import QApplication

from models import story_edit_notes
from models.gpt_image_model import GptImageModel
from models.story_project_model import MIN_VALID_VIDEO_BYTES, scan_story_project
from services import quick_review_store
from views.gpt_image_review_dialog import GptImageReviewDialog, _zoom_bucket_dim
from views.story_quick_review_cards import _StoryVideoSinkWidget
from views.story_review_widget import StoryReviewWidget
from views.visual_review_tab import VisualReviewTabWidget

_QAPP_REF: QApplication | None = None


def _ensure_app() -> QApplication:
    global _QAPP_REF
    app = QApplication.instance()
    if app is None:
        app = QApplication([])
    _QAPP_REF = app
    return app


def _make_png(path: Path, size=(64, 64), color=(50, 130, 210)) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    buf = io.BytesIO()
    Image.new("RGB", size, color).save(buf, format="PNG")
    path.write_bytes(buf.getvalue())
    return path


def test_story_edit_notes_cache_isolation_and_invalidation(tmp_path: Path):
    proj_dir = tmp_path / "story_p1"
    proj_dir.mkdir()
    doc = story_edit_notes.empty_edit_notes("story_p1")
    doc["global_note"] = "initial note"
    story_edit_notes.save_project_edit_notes(proj_dir, doc)

    notes_path = proj_dir / story_edit_notes.EDIT_NOTES_FILENAME
    read_count = 0
    orig_read_text = Path.read_text

    def _spy_read_text(self, *args, **kwargs):
        nonlocal read_count
        if os.path.normcase(str(self)) == os.path.normcase(str(notes_path)):
            read_count += 1
        return orig_read_text(self, *args, **kwargs)

    with patch.object(Path, "read_text", _spy_read_text):
        d1 = story_edit_notes.load_project_edit_notes(proj_dir)
        d1["global_note"] = "MUTATED LOCALLY"
        d2 = story_edit_notes.load_project_edit_notes(proj_dir)
        assert read_count == 1, f"Expected 1 disk read, got {read_count}"
        assert d2["global_note"] == "initial note"

        d2["global_note"] = "saved note"
        story_edit_notes.save_project_edit_notes(proj_dir, d2)
        d3 = story_edit_notes.load_project_edit_notes(proj_dir)
        assert read_count == 2
        assert d3["global_note"] == "saved note"


def test_story_project_model_single_pass_videos_lookup(tmp_path: Path):
    proj = tmp_path / "01_test_story"
    videos_dir = proj / "videos"
    videos_dir.mkdir(parents=True)
    for i in range(1, 9):
        seg = proj / f"0{i}_seg{i}"
        seg.mkdir()
        (seg / "prompt.txt").write_text(f"Prompt for segment {i}", encoding="utf-8")
        _make_png(seg / "01_ref.png")
        if i <= 3:
            (videos_dir / f"0{i}_seg{i}.mp4").write_bytes(b"0" * (MIN_VALID_VIDEO_BYTES + 16))

    scandir_counts: dict[str, int] = {}
    orig_scandir = os.scandir

    def _spy_scandir(path="."):
        k = os.path.normcase(str(path))
        scandir_counts[k] = scandir_counts.get(k, 0) + 1
        return orig_scandir(path)

    with patch("os.scandir", side_effect=_spy_scandir):
        res = scan_story_project(proj)

    assert res["total_segments"] == 8
    assert res["completed_segments"] == 3
    assert res["pending_segments"] == 5
    for i in range(1, 9):
        seg = res["segments"][i - 1]
        assert len(seg["images"]) == 1
        assert f"segment {i}" in seg["prompt"]
        assert seg["completed"] == (i <= 3)

    vdir_key = os.path.normcase(str(videos_dir))
    assert scandir_counts.get(vdir_key, 0) == 1, f"Expected 1 videos/ scan, got {scandir_counts.get(vdir_key)}"
    for i in range(1, 9):
        skey = os.path.normcase(str(proj / f"0{i}_seg{i}"))
        assert scandir_counts.get(skey, 0) == 1, f"Expected 1 scan for seg {i}, got {scandir_counts.get(skey)}"


def test_quick_review_store_fast_save_and_single_scan(tmp_path: Path):
    root = tmp_path / "suites"
    suite = root / "suite_a"
    vdir = suite / "videos"
    vdir.mkdir(parents=True)
    f1 = vdir / "01.mp4"
    f2 = vdir / "02.mp4"
    f1.write_bytes(b"v1")
    f2.write_bytes(b"v2")

    # Fast-path save with canonical relative item_key skips _collect_media_files_in_suite
    with patch.object(
        quick_review_store,
        "_collect_media_files_in_suite",
        wraps=quick_review_store._collect_media_files_in_suite,
    ) as spy_collect:
        res = quick_review_store.save_suite_review_updates(
            suite,
            [{"item_key": "videos/01.mp4", "status": "approved", "note": "ok"}],
        )
        assert res["saved_count"] == 1
        assert spy_collect.call_count == 0

    # Fallback still resolves basename-only key in nested subfolder
    res2 = quick_review_store.save_suite_review_updates(
        suite,
        [{"item_key": "02.mp4", "status": "rework", "note": "fix"}],
    )
    assert res2["saved_items"][0]["item_key"] == "videos/02.mp4"

    # discover_suites_from_folder(include_files=True) + precollected_files scans suite once
    discovered = quick_review_store.discover_suites_from_folder(root, include_images=False, include_files=True)
    assert len(discovered) == 1
    assert "_files" in discovered[0]
    with patch.object(
        quick_review_store,
        "_collect_media_files_in_suite",
        side_effect=AssertionError("Should reuse precollected_files"),
    ):
        items = quick_review_store.collect_suite_review_items(
            discovered[0]["suite_dir"],
            suite_name=discovered[0]["suite_name"],
            precollected_files=discovered[0]["_files"],
        )
    assert len(items) == 2
    by_k = {it["item_key"]: it for it in items}
    assert by_k["videos/01.mp4"]["status"] == "approved"
    assert by_k["videos/02.mp4"]["status"] == "rework"


def test_story_video_sink_throttle_and_nonblocking_release():
    _ensure_app()
    sink_w = _StoryVideoSinkWidget()
    sink_w.resize(240, 420)
    sink_w.begin_playback()

    emitted = []
    sink_w.first_frame_ready.connect(lambda tok: emitted.append(tok))

    fake_frame = MagicMock()
    fake_frame.isValid.return_value = True
    fake_frame.toImage.return_value = QImage(1080, 1920, QImage.Format.Format_RGB32)

    # First frame is ALWAYS accepted immediately even before visible/throttle
    sink_w._on_video_frame(fake_frame)
    assert len(emitted) == 1
    assert fake_frame.toImage.call_count == 1
    assert sink_w._frame_img is not None
    assert sink_w._frame_img.width() <= int(240 * max(1.0, sink_w.devicePixelRatioF()) * 1.5)

    # Rapid subsequent frames within <30ms are dropped when visible
    with patch.object(sink_w, "isVisible", return_value=True):
        sink_w._on_video_frame(fake_frame)
        sink_w._on_video_frame(fake_frame)
        assert fake_frame.toImage.call_count == 1

    # release_media(wait_workers=False) skips waitForDone
    rw = StoryReviewWidget()
    try:
        with patch.object(rw._thumb_pool, "waitForDone") as spy_wait:
            rw.release_media(wait_workers=False)
            assert spy_wait.call_count == 0
            rw.release_media(wait_workers=True)
            assert spy_wait.call_count == 1
    finally:
        rw.cleanup()


def test_gpt_image_review_zoom_buckets_and_batch_dir_cache(tmp_path: Path):
    _ensure_app()
    assert _zoom_bucket_dim(140) == 160
    assert _zoom_bucket_dim(185) == 240
    assert _zoom_bucket_dim(190) == 240
    assert _zoom_bucket_dim(195) == 240
    assert _zoom_bucket_dim(310) == 340
    assert _zoom_bucket_dim(450) == 480
    assert _zoom_bucket_dim(700) == 480

    ws = tmp_path / "gpt_ws"
    root = tmp_path / "gpt_root"
    ws.mkdir()
    root.mkdir()
    model = GptImageModel(ws)
    model.set_projects_root_dir(str(root))
    dlg = GptImageReviewDialog(model)
    try:
        entered = 0
        orig_bdc = model.batch_dir_cache

        def _spy_bdc():
            nonlocal entered
            entered += 1
            return orig_bdc()

        with patch.object(model, "batch_dir_cache", side_effect=_spy_bdc):
            dlg.reload_all()
        assert entered >= 1
    finally:
        dlg.close()


def test_visual_review_search_debounce_and_scoped_reload(tmp_path: Path):
    _ensure_app()
    s1 = tmp_path / "suite_1"
    s2 = tmp_path / "suite_2"
    (s1 / "videos").mkdir(parents=True)
    (s2 / "videos").mkdir(parents=True)
    (s1 / "videos" / "01.mp4").write_bytes(b"a")
    (s2 / "videos" / "02.mp4").write_bytes(b"b")

    with patch.object(VisualReviewTabWidget, "_rebuild_grid") as spy_rebuild:
        tab = VisualReviewTabWidget()
        try:
            assert hasattr(tab, "_search_coalescer")
            tab.txt_search.setText("a")
            tab.txt_search.setText("ab")
            tab.txt_search.setText("abc")
            assert spy_rebuild.call_count == 0
            tab._search_coalescer.flush()
            assert spy_rebuild.call_count == 1

            tab._suites = [
                {"suite_dir": str(s1), "suite_name": "suite_1", "is_flowcue_project": False, "items": []},
                {"suite_dir": str(s2), "suite_name": "suite_2", "is_flowcue_project": False, "items": []},
            ]
            called_dirs: list[str] = []

            def _fake_collect(sd, **_kw):
                called_dirs.append(os.path.normcase(os.path.abspath(str(sd))))
                return []

            with patch("views.visual_review_tab.collect_suite_review_items", side_effect=_fake_collect):
                tab.reload_review_states_from_disk({"suite_dir": str(s1)})
            assert called_dirs == [os.path.normcase(os.path.abspath(str(s1)))]
        finally:
            tab.shutdown()
