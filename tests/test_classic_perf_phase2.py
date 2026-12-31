# -*- coding: utf-8 -*-
"""
Unit tests for FlowCue Classic 2.1.47 Phase 2 Performance Optimizations:
  1. LocalIndexDB: diff-based sync_workspace_projects + batch_update_project_status_cache
  2. SegmentVisualBatchManagerDialog: bounded _load_qpixmap_fast + in-place ResourceImageCard usage update
  3. VideoCompareWidget: single-item list update + debounced cut/extract save + throttled seek
  4. VideoChecker: pre-listed Flow roots in check_all_projects()
  5. reels_card_helper: dir_cache avoids repeated card directory scans across projects
  6. BatchReelsTabWidget: deferred cards drawer table + refresh=False sync + worker deleteLater()
"""
from __future__ import annotations

import io
import json
import os
import sys
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
os.environ.setdefault("FLOWCUE_DISABLE_MCP_BRIDGE", "1")

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from PIL import Image
from PyQt6.QtCore import Qt
from PyQt6.QtWidgets import QApplication, QListWidgetItem

from models.project_model import ProjectModel
from services import reels_card_helper
from services.local_index_db import LocalIndexDB
from services.video_checker import VideoChecker
from views.batch_reels_tab import BatchReelsTabWidget
from views.segment_multi_select_dialog import ResourceImageCard, _load_qpixmap_fast
from views.video_compare_widget import VideoCompareWidget


_QAPP_REF: QApplication | None = None


def _ensure_app() -> QApplication:
    global _QAPP_REF
    app = QApplication.instance()
    if app is None:
        app = QApplication([])
    _QAPP_REF = app
    return app


def _make_png(path: Path, size=(2000, 2000), color=(40, 140, 220)) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    buf = io.BytesIO()
    Image.new("RGB", size, color).save(buf, format="PNG")
    path.write_bytes(buf.getvalue())
    return path


def test_local_index_db_diff_sync_and_batch_status_cache(tmp_path: Path):
    db_path = tmp_path / "index.db"
    db = LocalIndexDB(db_path=db_path)

    base = tmp_path / "ws"
    base.mkdir()
    for i in range(1, 51):
        (base / f"{i:02d}_proj{i}-flow").mkdir()

    # First sync writes all 50 rows
    rows1 = db.sync_workspace_projects(base)
    assert len(rows1) == 50

    # Second identical sync should skip writes (0 executemany/INSERT/UPDATE/DELETE)
    real_connect = db._connect
    sql_writes: list[str] = []

    class _SpyConn:
        def __init__(self, conn):
            self._conn = conn

        def execute(self, sql, *args, **kwargs):
            s = sql.lstrip().upper()
            if s.startswith(("INSERT", "UPDATE", "DELETE", "REPLACE")):
                sql_writes.append(s)
            return self._conn.execute(sql, *args, **kwargs)

        def executemany(self, sql, *args, **kwargs):
            sql_writes.append("EXECUTEMANY:" + sql.lstrip().upper()[:20])
            return self._conn.executemany(sql, *args, **kwargs)

        def __getattr__(self, name):
            return getattr(self._conn, name)

        def __enter__(self):
            self._conn.__enter__()
            return self

        def __exit__(self, *args):
            return self._conn.__exit__(*args)

    from contextlib import contextmanager

    @contextmanager
    def _spy_connect():
        with real_connect() as conn:
            yield _SpyConn(conn)

    with patch.object(db, "_connect", side_effect=_spy_connect):
        db.sync_workspace_projects(base)
    assert sql_writes == [], f"Expected zero writes on unchanged sync, got {sql_writes}"

    # Batch status update commits all 50 in one connection/transaction
    connect_calls = 0

    def _counting_connect():
        nonlocal connect_calls
        connect_calls += 1
        return real_connect()

    batch_rows = [
        (r["id"], 5, 1, 2)
        for r in rows1
    ]
    with patch.object(db, "_connect", side_effect=_counting_connect):
        updated = db.batch_update_project_status_cache(base, batch_rows)
    assert updated == 50
    assert connect_calls == 1

    # Verify persisted values
    queried = db.query_workspace_projects(base)
    assert len(queried) == 50
    by_id = {q["id"]: q for q in queried}
    assert by_id["01_proj1-flow"]["already"] == 5
    assert by_id["01_proj1-flow"]["missing"] == 1
    assert by_id["01_proj1-flow"]["pending"] == 2
    assert by_id["01_proj1-flow"]["total"] == 8
    assert by_id["50_proj50-flow"]["already"] == 5


def test_load_qpixmap_fast_bounded_and_resource_card_in_place(tmp_path: Path):
    _ensure_app()
    big_png = _make_png(tmp_path / "big.png", size=(2000, 2000))
    cache: dict = {}
    pm = _load_qpixmap_fast(big_png, cache, max_dim=512)
    assert not pm.isNull()
    assert max(pm.width(), pm.height()) <= 512

    card = ResourceImageCard(img_path=big_png, pixmap=pm, usage_count=2)
    card_id_before = id(card)
    card.set_usage_count(7)
    assert id(card) == card_id_before
    assert card.usage_count == 7
    assert "7" in card._badge_lbl.text()


def test_video_compare_in_place_list_update_debounced_save_and_seek(tmp_path: Path):
    _ensure_app()
    proj_dir = tmp_path / "01_test-flow"
    (proj_dir / "downloads" / "videos").mkdir(parents=True)
    pm = ProjectModel(proj_dir)
    pm.project_id = "01_test-flow"
    pm.spanish_segments = [
        {"text": f"Segment {i} text", "video_duration": 8.0, "cut_in": 0.0, "cut_out": 8.0}
        for i in range(1, 5)
    ]

    w = VideoCompareWidget()
    w.project_model = pm
    w.project_path = proj_dir
    w.video_report = {
        "segments_detail": [
            {
                "index": i + 1,
                "label": f"{i + 1:02d}",
                "text": seg["text"],
                "found": True,
                "already_in_target": True,
            }
            for i, seg in enumerate(pm.spanish_segments)
        ]
    }
    w._populate_segment_list()
    assert w.list_segments.count() == 4
    w.current_segment_index = 1
    item_before = w.list_segments.item(1)
    assert item_before is not None

    with patch.object(pm, "save") as spy_save, patch.object(
        w, "_populate_segment_list", wraps=w._populate_segment_list
    ) as spy_populate:
        for k in range(10):
            w._save_current_segment_cut(0.1, 5.0 + k * 0.1)
        # No immediate save or full list rebuild
        assert spy_save.call_count == 0
        assert spy_populate.call_count == 0
        # Same QListWidgetItem updated in-place
        assert w.list_segments.item(1) is item_before
        assert "[5.8s]" in item_before.text()
        # Flush triggers exactly 1 save
        w._flush_project_save()
        assert spy_save.call_count == 1

    # Throttled seek coalesces rapid calls
    fake_player = MagicMock()
    w.media_player = fake_player
    for t in [0.5, 1.0, 1.5, 2.0, 2.5]:
        w._on_timeline_bar_seek(t)
    assert fake_player.setPosition.call_count == 0
    w._seek_coalescer.flush()
    assert fake_player.setPosition.call_count == 1
    fake_player.setPosition.assert_called_with(2500)
    w.cleanup()


def test_video_checker_prelisted_flow_roots(tmp_path: Path):
    base = tmp_path / "workspace"
    flow_root = base / "Flow"
    flow_root.mkdir(parents=True)
    proj_list = []
    for i in range(1, 6):
        pdir = base / f"{i:02d}_proj{i}-flow"
        (pdir / "downloads" / "videos").mkdir(parents=True)
        pm = ProjectModel(pdir)
        pm.project_id = f"{i:02d}_proj{i}-flow"
        pm.index = i
        pm.col1_name = f"proj{i}"
        pm.spanish_segments = [{"text": "hola mundo"}]
        pm.save()
        (flow_root / f"{i:02d}_proj{i}-flow").mkdir()
        ((flow_root / f"{i:02d}_proj{i}-flow") / "01.mp4").write_bytes(b"mp4")
        proj_list.append({"id": pm.project_id, "path": str(pdir)})

    flow_root_norm = os.path.normcase(str(flow_root))
    iterdir_counts = {"flow_root": 0}
    real_iterdir = Path.iterdir

    def _spy_iterdir(self):
        if os.path.normcase(str(self)) == flow_root_norm:
            iterdir_counts["flow_root"] += 1
        return real_iterdir(self)

    with patch.object(Path, "iterdir", _spy_iterdir):
        report = VideoChecker.check_all_projects(proj_list, base)

    assert report["total_projects"] == 5
    assert report["pending_count_total"] == 5
    assert iterdir_counts["flow_root"] == 1, f"Expected 1 flow_root scan, got {iterdir_counts['flow_root']}"


def test_reels_card_helper_dir_cache_scans_once(tmp_path: Path):
    title_dir = tmp_path / "titles"
    phone_dir = tmp_path / "phones"
    dated = title_dir / "2026-12-25"
    _make_png(dated / "01_alpha_title_card.png", size=(100, 100))
    _make_png(dated / "02_beta_title_card.png", size=(100, 100))
    _make_png(phone_dir / "shared_phone.png", size=(100, 100))

    pms = [
        SimpleNamespace(
            project_id=f"0{i}_{name}",
            project_dir=str(tmp_path / name),
            title_brief="Hola",
            title_spoken_text="Hola",
            title_card_path="",
            title_card_end_sec=2.0,
            phone_card_name="shared_phone",
            phone_card_path="",
            phone_card_start_sec=0.0,
            col1_name=name,
            col7_notes="",
        )
        for i, name in [(1, "alpha"), (2, "beta"), (3, "gamma")]
    ]

    scan_counts: dict[str, int] = {}
    real_iterdir = Path.iterdir

    def _spy_iterdir(self):
        key = os.path.normcase(str(self))
        scan_counts[key] = scan_counts.get(key, 0) + 1
        return real_iterdir(self)

    cache: dict = {}
    with patch.object(Path, "iterdir", _spy_iterdir):
        results = [
            reels_card_helper.build_reels_card_overlays(
                pm,
                title_cards_dir=title_dir,
                phone_cards_dir=phone_dir,
                video_duration=10.0,
                dir_cache=cache,
            )
            for pm in pms
        ]

    assert results[0]["title_card_path"].endswith("01_alpha_title_card.png")
    assert results[1]["title_card_path"].endswith("02_beta_title_card.png")
    assert results[0]["phone_card_path"].endswith("shared_phone.png")
    assert results[2]["phone_card_path"].endswith("shared_phone.png")
    assert scan_counts.get(os.path.normcase(str(title_dir)), 0) == 1
    assert scan_counts.get(os.path.normcase(str(dated)), 0) == 1
    assert scan_counts.get(os.path.normcase(str(phone_dir)), 0) == 1


def test_batch_reels_tab_deferred_drawer_sync_and_cleanup_worker():
    _ensure_app()
    tab = BatchReelsTabWidget()
    tab._found_found_items = [
        {
            "project_name": "P1",
            "duration": 15.0,
            "cards_info": {"title_card_path": "a.png", "title_card_end_sec": 2.0, "title_brief": "T1"},
        },
        {
            "project_name": "P2",
            "duration": 20.0,
            "cards_info": {"title_card_path": "", "title_card_end_sec": 2.0, "title_brief": "T2"},
        },
    ]
    # Bulk-update table populates 2 rows cleanly and updates badge
    tab.cards_drawer_frame.setVisible(False)
    tab.tbl_reels_cards.setRowCount(0)
    tab._populate_reels_cards_table()
    assert tab.tbl_reels_cards.rowCount() == 2
    assert "(1/2)" in tab.btn_toggle_cards_drawer.text()

    # Sync with refresh=False skips refresh_merged_projects_list
    tab._engine_ready = True
    with patch.object(tab, "_is_process_alive", return_value=True), patch.object(
        tab, "refresh_merged_projects_list"
    ) as spy_refresh, patch.object(tab, "_send_ctrl_command") as spy_cmd:
        tab._sync_archived_projects_to_reels(refresh=False)
        assert spy_refresh.call_count == 0
        assert spy_cmd.call_count == 1

    # _cleanup_worker removes worker and calls deleteLater()
    fake_worker = MagicMock()
    fake_worker.action = "poll_status"
    tab._poll_in_flight = True
    tab._active_workers.append(fake_worker)
    tab._cleanup_worker(fake_worker)
    assert tab._poll_in_flight is False
    assert fake_worker not in tab._active_workers
    fake_worker.deleteLater.assert_called_once()
