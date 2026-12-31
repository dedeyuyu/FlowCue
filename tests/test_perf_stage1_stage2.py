# -*- coding: utf-8 -*-
"""Stage 1 & Stage 2 Architecture Optimization Regression Tests:
1. Lazy Tab Mounting + Deferred Theme Polishing (0/9 heavy tabs loaded on startup/theme switch)
2. VisibilityTimerGate + EventBatchCoalescer (timer gating + burst MCP event collapsing)
3. 3-Tier Thumbnail Cache (L1 Memory LRU + L2 Disk Cache + L3 Async Worker Pool & Generation Cancel)
4. Virtualized QListView + CuratedCardDelegate (2,000 cards in <0.2s, QPainter row & poster modes)
5. SQLite WAL+FTS5 LocalIndexDB (300 cards incremental sync, <50ms 1/2/3+ char CJK + EN search, StorageManager)
6. Out-of-Process ComputeWorkerManager (genuine child PID Pillow blur & SQLite sync)
"""

from __future__ import annotations

import json
import os
import shutil
import sys
import tempfile
import time
from pathlib import Path
from unittest.mock import patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from PyQt6.QtCore import QModelIndex, QRect, QSize, Qt, QTimer
from PyQt6.QtGui import QPainter, QPixmap
from PyQt6.QtWidgets import QApplication, QListView, QMessageBox, QStyleOptionViewItem, QWidget


def _make_png(path: Path, color=(40, 120, 240, 255), size=(120, 90)):
    from PIL import Image
    path.parent.mkdir(parents=True, exist_ok=True)
    Image.new("RGBA", size, color).save(path, format="PNG")


def test_1_lazy_tabs_and_deferred_theme(app):
    from models.config_manager import ConfigManager
    from views.main_window import MainWindow

    lazy_keys = (
        "batch_generate", "browser_manager", "hosted_mode",
        "story_video", "gpt_image", "colab_compute",
        "visual_review", "batch_reels", "creative_atlas",
    )
    os.environ["FLOWCUE_DISABLE_MCP_BRIDGE"] = "1"
    with tempfile.TemporaryDirectory() as tmp:
        ws = Path(tmp) / "ws"
        pb = Path(tmp) / "proj"
        ws.mkdir(parents=True)
        pb.mkdir(parents=True)
        cm = ConfigManager(ws)
        cm.base_path = str(pb)
        cm.project_workspaces = [{"id": "ws_1", "name": "项目管理", "base_path": str(pb)}]
        cm.active_workspace_id = "ws_1"
        cm.save()

        with patch.object(QMessageBox, "information"), patch.object(QMessageBox, "warning"):
            win = MainWindow(str(ws))
            try:
                # 0 of 9 heavy tabs loaded at startup
                for k in lazy_keys:
                    assert win.is_tab_loaded(k) is False, f"{k} should not be eagerly instantiated"

                # Theme switching must NOT wake unvisited heavy tabs
                win.apply_theme_mode("dark", save_config=False)
                win.apply_theme_mode("light", save_config=False)
                for k in lazy_keys:
                    assert win.is_tab_loaded(k) is False, f"theme switch woke {k} prematurely"

                # Accessing story_video_tab materializes ONLY story_video at its exact slot
                sv = win.story_video_tab
                assert sv is not None
                assert win.is_tab_loaded("story_video") is True
                assert win.is_tab_loaded("gpt_image") is False
                assert win.is_tab_loaded("creative_atlas") is False
                idx_sv = win.main_tab_widget.indexOf(sv)
                assert idx_sv >= 0 and "故事视频" in win.main_tab_widget.tabText(idx_sv)

                # Clicking sidebar button for creative_atlas materializes ONLY creative_atlas
                atlas_btn = next(b for b in win._sidebar_nav_buttons if b.property("tab_key") == "creative_atlas")
                atlas_btn.click()
                assert win.is_tab_loaded("creative_atlas") is True
                assert win.main_tab_widget.currentWidget() is win.creative_atlas_tab
                assert atlas_btn.isChecked() is True
            finally:
                win.close()
                win.deleteLater()
                app.processEvents()

    print("PASS - Test 1: Lazy tab mounting (0/9 eager), deferred theme polish & sidebar materialization")


def test_2_visibility_timer_gate_and_event_coalescer(app):
    from services.perf_runtime import EventBatchCoalescer, gate_timer_by_visibility

    # VisibilityTimerGate test
    w = QWidget()
    t = QTimer(w)
    t.start(500)
    assert t.isActive() is True
    gate_timer_by_visibility(w, t, 500)
    # w starts hidden -> gate immediately stops timer
    assert t.isActive() is False

    w.show()
    app.processEvents()
    assert t.isActive() is True

    w.hide()
    app.processEvents()
    assert t.isActive() is False
    w.close()
    w.deleteLater()

    # EventBatchCoalescer test
    coalescer = EventBatchCoalescer(delay_ms=50)
    seen = []
    coalescer.batch_ready.connect(lambda ev, pl: seen.append((ev, dict(pl))))

    for i in range(10):
        coalescer.push("projects_changed", {"seq": i})
    coalescer.push("story_edit_progress", {"step": 1})
    assert len(seen) == 1 and seen[0][0] == "story_edit_progress"

    for i in range(9):
        coalescer.push("gpt_images_changed", {"seq": i})
    coalescer.push("refresh_all", {"from": "mcp"})

    deadline = time.monotonic() + 1.0
    while len(seen) < 2 and time.monotonic() < deadline:
        app.processEvents()
        time.sleep(0.01)
    coalescer.flush()

    assert len(seen) == 2, f"Expected urgent + single coalesced refresh_all, got: {seen}"
    assert seen[1][0] == "refresh_all"

    print("PASS - Test 2: VisibilityTimerGate pause/resume & EventBatchCoalescer burst collapse")


def test_3_three_tier_thumb_cache_and_async_loader(app):
    from services.thumb_cache import (
        AsyncThumbLoader,
        clear_thumb_cache,
        get_thumb_cache_stats,
        load_scaled_pixmap_cached,
        set_disk_cache_dir,
    )

    with tempfile.TemporaryDirectory() as tmp:
        tmp_p = Path(tmp)
        img1 = tmp_p / "hero1.png"
        img2 = tmp_p / "hero2.png"
        cache_dir = tmp_p / "disk_cache"
        _make_png(img1, color=(20, 140, 220, 255), size=(320, 240))
        _make_png(img2, color=(220, 90, 30, 255), size=(320, 240))

        set_disk_cache_dir(cache_dir)
        clear_thumb_cache(clear_disk=True)
        try:
            # 1) Cold load writes L2 disk cache & fills L1 memory LRU
            p1 = load_scaled_pixmap_cached(img1, 128, 128)
            assert not p1.isNull() and p1.width() <= 128
            assert any(cache_dir.glob("*.jpg"))

            # 2) Clear L1 only -> next sync load hits L2 disk cache
            clear_thumb_cache(clear_disk=False)
            p1_disk = load_scaled_pixmap_cached(img1, 128, 128)
            assert not p1_disk.isNull()
            assert get_thumb_cache_stats()["disk_hits"] >= 1

            # 3) AsyncThumbLoader + blurred ambient backdrop + stale generation cancellation
            loader = AsyncThumbLoader(max_workers=2)
            gen1 = loader.bump_generation("cards")
            cancelled_hits = []
            valid_hits = []

            # Schedule a stale job under gen1, then immediately bump to gen2
            loader.request(img2, 128, 128, scope="cards", generation=gen1, key="stale", on_ready=lambda k, px: cancelled_hits.append((k, px)))
            gen2 = loader.bump_generation("cards")
            loader.request_blurred_backdrop(
                img2, 240, 160, blur_radius=12, scope="cards", generation=gen2, key="bg2",
                on_ready=lambda k, px: valid_hits.append((k, px)),
            )

            deadline = time.monotonic() + 3.0
            while not valid_hits and time.monotonic() < deadline:
                app.processEvents()
                time.sleep(0.01)
            loader.wait_for_done(2000)
            app.processEvents()
            loader.shutdown()

            assert len(cancelled_hits) == 0, "Stale generation callback should be discarded"
            assert len(valid_hits) == 1 and valid_hits[0][0] == "bg2" and not valid_hits[0][1].isNull()
        finally:
            set_disk_cache_dir(None)
            clear_thumb_cache(clear_disk=False)

    print("PASS - Test 3: 3-Tier Thumb Cache (L1 + L2 Disk + L3 Async & Generation Cancel)")


def test_4_virtualized_card_model_and_delegate(app):
    from views.virtual_card_view import (
        CuratedCardDelegate,
        VirtualCardListModel,
        configure_virtual_card_list_view,
    )

    cards = [
        {
            "id": f"card_{i:04d}",
            "title": f"悬疑三秒强钩子 #{i}",
            "summary": "黄金三秒反常识开场 + 推镜呼吸感",
            "category": "plot",
            "cat_label": "🎬 剧情创作",
            "cat_short": "剧情",
            "cli_alias": f"hook-{i}",
            "pinned": (i % 5 == 0),
            "cover_abs": "",
        }
        for i in range(2000)
    ]

    model = VirtualCardListModel()
    t0 = time.perf_counter()
    model.set_cards(cards)
    elapsed = time.perf_counter() - t0
    assert elapsed < 0.2, f"VirtualCardListModel.set_cards(2000) too slow: {elapsed:.3f}s"
    assert model.rowCount() == 2000
    assert model.index_of_id("card_1234") == 1234

    view = QListView()
    view.setModel(model)
    for variant in ("row", "poster"):
        configure_virtual_card_list_view(view, variant=variant)
        delegate = CuratedCardDelegate(view, variant=variant, thumb_scope=f"v_{variant}")
        view.setItemDelegate(delegate)
        view.resize(460, 420)
        canvas = QPixmap(460, 280)
        canvas.fill(Qt.GlobalColor.transparent)
        painter = QPainter(canvas)
        opt = QStyleOptionViewItem()
        opt.rect = QRect(0, 0, 440, 240 if variant == "poster" else 84)
        delegate.paint(painter, opt, model.index(0, 0))
        painter.end()
        assert view.indexWidget(model.index(0, 0)) is None

    view.close()
    view.deleteLater()
    print(f"PASS - Test 4: Virtualized 2,000 cards loaded in {elapsed*1000:.1f}ms & painted cleanly (0 QWidgets)")


def test_5_sqlite_wal_fts5_atlas_and_workspace_index(app):
    from models.creative_atlas_model import CreativeAtlasModel
    from models.storage_manager import StorageManager

    with tempfile.TemporaryDirectory() as tmp:
        tmp_p = Path(tmp)
        atlas_root = tmp_p / "atlas"
        atlas = CreativeAtlasModel(atlas_root)
        atlas.ensure_initialized()

        # Bulk-seed 300 card.json files directly to test incremental SQLite sync speed
        croot = atlas_root / "cards"
        for i in range(300):
            cid = f"c_{i:03d}"
            cdir = croot / cid
            cdir.mkdir(parents=True, exist_ok=True)
            title = "悬疑三秒神迹开场" if i == 42 else ("悬疑对比镜头" if i == 99 else f"常规分镜卡牌 #{i}")
            card = {
                "id": cid,
                "title": title,
                "category": "camera_motion" if i % 2 == 0 else "plot",
                "tags": ["推镜", "dolly_zoom"] if i == 42 else ["基础"],
                "target_stages": ["video_prompt"] if i % 2 == 0 else ["script"],
                "summary": f"Summary for {title}",
                "core_principles": "Quick tension rise before 2.5s",
                "prompt_blueprint": "Subtle dolly zoom onto protagonist",
                "pitfalls": ["避免剪辑过碎"],
                "media_files": [],
                "cover_file": "",
                "rating": 5,
                "use_count": 0,
                "pinned": (i == 42),
                "cli_alias": "hook-42" if i == 42 else "",
                "created_at": 1700000000.0 + i,
                "updated_at": 1700000000.0 + i,
            }
            (cdir / "card.json").write_text(json.dumps(card, ensure_ascii=False), encoding="utf-8")

        t0 = time.perf_counter()
        idx_all = atlas.build_compact_index()
        t_sync = (time.perf_counter() - t0) * 1000.0
        assert len(idx_all) == 300

        # 2-char Chinese query ("悬疑")
        t1 = time.perf_counter()
        r2 = atlas.list_cards(query="悬疑")
        q2_ms = (time.perf_counter() - t1) * 1000.0
        assert {c["id"] for c in r2} == {"c_042", "c_099"}
        assert q2_ms < 50.0, f"2-char query too slow: {q2_ms:.1f}ms"

        # 3-char Chinese query ("悬疑三") via FTS5 trigram
        t2 = time.perf_counter()
        r3 = atlas.list_cards(query="悬疑三")
        q3_ms = (time.perf_counter() - t2) * 1000.0
        assert [c["id"] for c in r3] == ["c_042"]
        assert q3_ms < 50.0, f"3-char FTS5 query too slow: {q3_ms:.1f}ms"

        # English query + pinned + cli_alias preservation
        r_en = atlas.list_cards(query="dolly_zoom", pinned_only=True)
        assert len(r_en) == 1 and r_en[0]["id"] == "c_042" and r_en[0]["cli_alias"] == "hook-42"

        # External file delete auto-syncs cleanly
        shutil.rmtree(croot / "c_099")
        r2_after = atlas.list_cards(query="悬疑")
        assert [c["id"] for c in r2_after] == ["c_042"]

        # Workspace StorageManager SQLite project index + search
        ws_dir = tmp_p / "ws_cfg"
        proj_base = tmp_p / "proj_base"
        ws_dir.mkdir(parents=True)
        proj_base.mkdir(parents=True)
        for idx, (c1, c7) in enumerate([("圣经奇观", "es"), ("天使降临", "en"), ("日常测试", "es")], 1):
            (proj_base / f"{idx:02d}_{c1}_{c7}-flow").mkdir(parents=True)

        sm = StorageManager(ws_dir, initial_base_path=str(proj_base), persist_global=False)
        projs = sm.list_projects()
        assert len(projs) == 3
        found_p = sm.search_projects("天使")
        assert len(found_p) == 1 and found_p[0]["col1"] == "天使降临"

    print(f"PASS - Test 5: SQLite WAL+FTS5 synced 300 cards ({t_sync:.1f}ms) & queried in {q2_ms:.1f}ms / {q3_ms:.1f}ms")


def test_6_out_of_process_compute_worker(app):
    from services.compute_tasks import compute_atlas_cover_and_blur, compute_sync_atlas_sqlite
    from services.compute_worker import ComputeWorkerManager

    with tempfile.TemporaryDirectory() as tmp:
        tmp_p = Path(tmp)
        src_img = tmp_p / "src.png"
        cover_dst = tmp_p / "out" / "cover.jpg"
        blur_dst = tmp_p / "out" / "blur.jpg"
        _make_png(src_img, color=(80, 180, 250, 255), size=(400, 300))

        atlas_root = tmp_p / "atlas_mp"
        cdir = atlas_root / "cards" / "mp_card_01"
        cdir.mkdir(parents=True, exist_ok=True)
        (cdir / "card.json").write_text(
            json.dumps({"id": "mp_card_01", "title": "多进程提炼卡牌", "category": "plot"}, ensure_ascii=False),
            encoding="utf-8",
        )

        mgr = ComputeWorkerManager(max_workers=1, use_processes=True)
        done_results = []
        errors = []
        try:
            mgr.submit(
                compute_atlas_cover_and_blur,
                str(src_img),
                str(cover_dst),
                str(blur_dst),
                on_done=lambda r: done_results.append(("cover", r)),
                on_error=lambda e: errors.append(("cover", e)),
            )
            mgr.submit(
                compute_sync_atlas_sqlite,
                str(atlas_root),
                on_done=lambda r: done_results.append(("sync", r)),
                on_error=lambda e: errors.append(("sync", e)),
            )

            deadline = time.monotonic() + 15.0
            while len(done_results) < 2 and not errors and time.monotonic() < deadline:
                app.processEvents()
                time.sleep(0.02)

            assert not errors, f"Worker error: {errors}"
            assert len(done_results) == 2
            assert mgr.is_using_processes() is True

            res_map = dict(done_results)
            main_pid = os.getpid()
            assert res_map["cover"]["pid"] != main_pid
            assert res_map["cover"]["cover_ok"] is True and cover_dst.is_file()
            assert res_map["cover"]["blur_ok"] is True and blur_dst.is_file()
            assert res_map["sync"]["pid"] != main_pid
            assert res_map["sync"]["upserted"] == 1
        finally:
            mgr.shutdown(wait=True)

    print("PASS - Test 6: Out-of-process ComputeWorkerManager ran Pillow & SQLite sync in child PID")


def main():
    app = QApplication.instance() or QApplication(sys.argv)
    test_1_lazy_tabs_and_deferred_theme(app)
    test_2_visibility_timer_gate_and_event_coalescer(app)
    test_3_three_tier_thumb_cache_and_async_loader(app)
    test_4_virtualized_card_model_and_delegate(app)
    test_5_sqlite_wal_fts5_atlas_and_workspace_index(app)
    test_6_out_of_process_compute_worker(app)
    print("\nALL STAGE 1 & STAGE 2 PERFORMANCE ARCHITECTURE TESTS PASSED.")


if __name__ == "__main__":
    main()
