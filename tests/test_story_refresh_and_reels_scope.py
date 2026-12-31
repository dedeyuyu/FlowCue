# -*- coding: utf-8 -*-
"""Tests for StoryVideoTabWidget hot folder/image/prompt refresh without restarting."""

import os
import sys
import tempfile
from pathlib import Path

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from PyQt6.QtWidgets import QApplication
from models.config_manager import ConfigManager
from views.story_video_tab import StoryVideoTabWidget


class _Sig:
    def connect(self, _fn):
        pass


class _FakePS:
    def __init__(self):
        self.client_connected_signal = _Sig()
        self.client_disconnected_signal = _Sig()
        self.client_updated_signal = _Sig()
        self.alarm_detected_signal = _Sig()
        self.rpc_response_signal = _Sig()
        self.hosted_event_signal = _Sig()

    def is_running(self):
        return False

    def get_online_clients(self, platform=None):
        return []

    def start(self):
        return True

    def stop(self):
        pass


def _make_png(path: Path):
    # Minimal valid 1x1 PNG
    import base64
    raw = base64.b64decode(
        "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mNk+A8AAQUBAScY42YAAAAASUVORK5CYII="
    )
    path.write_bytes(raw)


def test_story_hot_refresh(app):
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp) / "story_root"
        p1 = root / "01_TestStory"
        seg1 = p1 / "EP01_SC01_SEG01_10s_Opening"
        seg1.mkdir(parents=True, exist_ok=True)
        _make_png(seg1 / "@image1_scene.png")
        (seg1 / "EP01_SC01_SEG01_10s_Opening.txt").write_text("Prompt referencing @image1", encoding="utf-8")

        p2 = root / "02_SecondStory"
        seg2_a = p2 / "EP01_SC01_SEG01_8s_First"
        seg2_a.mkdir(parents=True, exist_ok=True)
        _make_png(seg2_a / "@image1_p2.png")
        (seg2_a / "EP01_SC01_SEG01_8s_First.txt").write_text("Second prompt @image1", encoding="utf-8")

        cfg_dir = Path(tmp) / "cfg"
        cfg_dir.mkdir(parents=True, exist_ok=True)
        cm = ConfigManager(cfg_dir)
        cm.story_root_dir = str(root)
        cm.save()

        srv = _FakePS()
        tab = StoryVideoTabWidget(srv, cm, None)
        try:
            tab.reload_story_projects()
            assert len(tab.projects) == 2
            assert tab.tbl_segments.rowCount() == 1
            assert "Prompt referencing @image1" in tab.txt_seg_prompt.toPlainText()

            # Check watcher tracks root, projects, segment dirs, and prompt files
            watched_dirs = set(tab._fs_watcher.directories())
            assert str(root.resolve()) in watched_dirs
            assert str(seg1.resolve()) in watched_dirs
            assert hasattr(tab, "btn_seg_refresh")

            # Add a new image, update prompt, and add a brand-new segment folder on disk WITHOUT restart
            _make_png(seg1 / "@image2_hero.png")
            (seg1 / "EP01_SC01_SEG01_10s_Opening.txt").write_text("Updated prompt @image1 @image2", encoding="utf-8")
            seg1_b = p1 / "EP01_SC01_SEG02_12s_Climax"
            seg1_b.mkdir(parents=True, exist_ok=True)
            _make_png(seg1_b / "@image1_climax.png")
            (seg1_b / "EP01_SC01_SEG02_12s_Climax.txt").write_text("Climax @image1", encoding="utf-8")

            # Also add new image & segment to Project 2 before clicking Project 2 in UI
            _make_png(seg2_a / "@image2_extra.png")
            (seg2_a / "EP01_SC01_SEG01_8s_First.txt").write_text("Second updated @image1 @image2", encoding="utf-8")

            # Simulate clicking Project 2 -> real-time disk rescan picks up newly added image & prompt immediately
            tab._on_project_selected(1)
            assert "Second updated @image1 @image2" in tab.txt_seg_prompt.toPlainText()
            assert len(tab.current_project["segments"][0]["images"]) == 2

            # Manual refresh button re-scans entire root and picks up Project 1's new segment + images
            tab.list_projects.setCurrentRow(0)
            tab._on_project_selected(0)
            tab.on_manual_refresh_story()
            assert len(tab.current_project["segments"]) == 2
            assert len(tab.current_project["segments"][0]["images"]) == 2
            assert "Updated prompt @image1 @image2" in tab.current_project["segments"][0]["prompt"]
            assert not tab.lbl_copy_banner.isHidden()
        finally:
            tab.cleanup()
            tab.close()
            tab.deleteLater()
            app.processEvents()

    print("PASS - StoryVideoTabWidget hot folder/image/prompt refresh & QFileSystemWatcher tests passed.")


if __name__ == "__main__":
    app = QApplication.instance() or QApplication(sys.argv)
    test_story_hot_refresh(app)
