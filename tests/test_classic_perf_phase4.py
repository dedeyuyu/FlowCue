# -*- coding: utf-8 -*-
"""
Unit tests for FlowCue Classic 2.1.47 Phase 4 Performance Optimizations:
  1. ConfigManager.load(): mtime+size cache skips repeated json.load() and invalidates on save()
  2. ProjectDetailWidget: lazy VideoCompareWidget creation on first visit / property access
  3. ThemeManager: dark-mode Show event skips redundant recursive walk when _theme_win_epoch matches
  4. BatchGenerateTabWidget: _build_project_video_lookup() resolves done status in O(1)
  5. BgmLibraryModel + BgmLibraryTabWidget: stat-cached scan_tracks(), duration_probed sentinel,
     in-place tag chip switching
  6. CreativeAtlasModel + DuetViralLibraryModel: list_categories() cache, sync=False compact index,
     DuetViralLibraryModel.load() stat cache
"""
from __future__ import annotations

import json
import os
import sys
from pathlib import Path
from unittest.mock import patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
os.environ.setdefault("FLOWCUE_DISABLE_MCP_BRIDGE", "1")

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from PyQt6.QtCore import QEvent
from PyQt6.QtWidgets import QApplication, QWidget

from models.bgm_library_model import BgmLibraryModel
from models.browser_manager_model import BrowserManagerModel
from models.config_manager import ConfigManager
from models.creative_atlas_model import CreativeAtlasModel
from models.duet_viral_library import DuetViralLibraryModel
from services.plugin_server import PluginServer
from services.theme_manager import ThemeManager, _ThemeEventFilter
from views.batch_generate_tab import BatchGenerateTabWidget
from views.bgm_library_tab import BgmLibraryTabWidget
from views.project_detail_widget import ProjectDetailWidget

_QAPP_REF: QApplication | None = None


def _ensure_app() -> QApplication:
    global _QAPP_REF
    app = QApplication.instance()
    if app is None:
        app = QApplication([])
    _QAPP_REF = app
    return app


def test_config_manager_load_mtime_cache(tmp_path: Path):
    cm = ConfigManager(tmp_path)
    cm.max_batch_points = 75
    assert cm.save() is True

    calls = 0
    real_load = json.load

    def _spy_json_load(*args, **kwargs):
        nonlocal calls
        calls += 1
        return real_load(*args, **kwargs)

    with patch("models.config_manager.json.load", side_effect=_spy_json_load):
        cm.load()
        cm.load()
        assert calls == 0, f"Expected 0 json.load on unchanged config, got {calls}"

        cm.load(force=True)
        assert calls == 1

    # Save updates stat cache so subsequent load() stays cached
    cm.max_batch_points = 90
    assert cm.save() is True
    calls = 0
    with patch("models.config_manager.json.load", side_effect=_spy_json_load):
        cm.load()
        assert calls == 0


def test_project_detail_widget_lazy_video_compare():
    _ensure_app()
    dw = ProjectDetailWidget()
    try:
        assert dw._video_compare_widget is None
        assert dw._compare_placeholder is not None
        vcw = dw.video_compare_widget
        assert vcw is not None
        assert dw._video_compare_widget is vcw
        assert dw._compare_placeholder is None
        assert dw.tabs.indexOf(vcw) != -1
    finally:
        dw.cleanup()


def test_theme_manager_dark_show_epoch_cache():
    app = _ensure_app()
    ThemeManager.apply_theme("dark", app)
    flt = _ThemeEventFilter(app)
    win = QWidget()
    try:
        ev = QEvent(QEvent.Type.Show)
        with patch.object(ThemeManager, "refresh_widget_style") as spy_ref:
            flt.eventFilter(win, ev)
            assert spy_ref.call_count == 1
            flt.eventFilter(win, ev)
            assert spy_ref.call_count == 1, "Second Show with same theme epoch should be skipped"

            ThemeManager._theme_epoch += 1
            flt.eventFilter(win, ev)
            assert spy_ref.call_count == 2
    finally:
        ThemeManager.apply_theme("light", app)
        win.close()


def test_batch_generate_prelisted_video_lookup(tmp_path: Path):
    _ensure_app()
    out_dir = tmp_path / "batch_out" / "DemoProj"
    out_dir.mkdir(parents=True)
    for i in range(1, 6):
        (out_dir / f"img_{i}.mp4").write_bytes(b"mp4data")

    ps = PluginServer(port=0)
    tab = BatchGenerateTabWidget(ps)
    proj = {
        "id": "p1",
        "name": "DemoProj",
        "images": [{"path": str(tmp_path / f"img_{i}.png")} for i in range(1, 11)],
    }
    tab.current_project = proj
    try:
        with patch.object(tab, "_get_batch_output_roots", return_value=(str(tmp_path / "batch_out"), str(tmp_path))), \
             patch.object(tab, "_get_batch_browser_download_dir", return_value=str(tmp_path / "dl")), \
             patch.object(tab.model, "resolve_flow_source_root", return_value=tmp_path / "dl") as spy_root:
            lookup = tab._build_project_video_lookup(proj)
            assert spy_root.call_count == 1
            done_flags = [
                tab._is_item_video_done(img, index=i, project=proj, prelisted_videos=lookup)[0]
                for i, img in enumerate(proj["images"])
            ]
            assert spy_root.call_count == 1
            assert done_flags == [True] * 5 + [False] * 5
    finally:
        tab.close()


def test_bgm_library_cache_probe_sentinel_and_inplace_chips(tmp_path: Path):
    _ensure_app()
    lib_dir = tmp_path / "bgm_lib"
    lib_dir.mkdir()
    bad_mp3 = lib_dir / "[平静]_broken.mp3"
    bad_mp3.write_bytes(b"not a real mp3")

    m = BgmLibraryModel(tmp_path / "data", library_dir=lib_dir)
    probe_calls = 0

    def _fake_probe(_p):
        nonlocal probe_calls
        probe_calls += 1
        return None

    with patch("models.bgm_library_model._probe_audio_duration", side_effect=_fake_probe):
        t1 = m.scan_tracks()
        assert len(t1) == 1
        assert probe_calls == 1
        # Cached filter hit: zero extra probes or scans
        t2 = m.scan_tracks(tag_filter="平静")
        assert len(t2) == 1
        assert probe_calls == 1
        # Even force_rescan skips re-probing unchanged corrupt file because duration_probed=True
        t3 = m.scan_tracks(force_rescan=True)
        assert len(t3) == 1
        assert probe_calls == 1

    bm_ws = tmp_path / "bm"
    bm_ws.mkdir()
    bm = BrowserManagerModel(bm_ws)
    ps = PluginServer(port=0)
    tab = BgmLibraryTabWidget(m, bm, ps)
    try:
        tab.reload_all()
        assert len(tab._tag_buttons) > 2
        btn_ids_before = {k: id(v) for k, v in tab._tag_buttons.items()}
        tab._select_tag_filter("平静")
        btn_ids_after = {k: id(v) for k, v in tab._tag_buttons.items()}
        assert btn_ids_before == btn_ids_after
    finally:
        tab.close()


def test_creative_atlas_and_duet_viral_caches(tmp_path: Path):
    atlas_root = tmp_path / "atlas"
    am = CreativeAtlasModel(atlas_root)
    am.ensure_initialized()

    read_calls = 0
    orig_read_text = Path.read_text

    def _spy_read_text(self, *args, **kwargs):
        nonlocal read_calls
        if self.name == am.MANIFEST_FILE:
            read_calls += 1
        return orig_read_text(self, *args, **kwargs)

    with patch.object(Path, "read_text", _spy_read_text):
        c1 = am.list_categories()
        c2 = am.list_categories()
        assert len(c1) == len(c2) and len(c1) > 0
        assert read_calls == 1

    # build_compact_index(sync=False) skips sync_atlas_root
    with patch.object(am._index_db(), "sync_atlas_root") as spy_sync:
        am.build_compact_index(sync=False)
        assert spy_sync.call_count == 0

    # DuetViralLibraryModel.load() stat cache
    viral_root = tmp_path / "duet_viral"
    dv = DuetViralLibraryModel(viral_root)
    dv._items = [{"video_id": "v1", "filename": "a.mp4"}]
    dv.save()

    dv_reads = 0

    def _spy_dv_read(self, *args, **kwargs):
        nonlocal dv_reads
        if self.name == dv.INDEX_FILE_NAME:
            dv_reads += 1
        return orig_read_text(self, *args, **kwargs)

    with patch.object(Path, "read_text", _spy_dv_read):
        assert len(dv.load()) == 1
        assert len(dv.load()) == 1
        assert dv_reads == 0
        assert len(dv.load(force=True)) == 1
        assert dv_reads == 1
