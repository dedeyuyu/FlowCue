# -*- coding: utf-8 -*-
"""
Regression tests for:
  1. 「制作合成」 (`models.duet_viral_library` + `views.duet_video_tab`) working without `numpy` (matching frozen EXE).
  2. 「📖 使用教程」 (`models.tutorial_catalog_model` + `views.tutorial_tab`):
     - 3 sections (`must_watch`, `talking_head`, `story_video`)
     - Primary / secondary split inside talking_head and story_video
     - Auto-expiring 7-day `🆕 新` badge
     - Cloudflare Worker login/catalog/refresh/lock contract (mocked HTTP)
     - Zero plaintext Drive links or passwords in shipped repo files
     - Read-only enforcement & headless PyQt6 widget + built-in player instantiation
"""
from __future__ import annotations

import importlib
import sys
import tempfile
from datetime import date, timedelta
from pathlib import Path
import unittest

from PIL import Image, ImageDraw


class _FakeResponse:
    def __init__(self, status_code: int, payload: dict) -> None:
        import json as _json
        self.status_code = status_code
        self._payload = payload
        self.content = _json.dumps(payload).encode("utf-8")

    def json(self) -> dict:
        return self._payload


class _FakeWorkerSession:
    def __init__(self, expected_pwd: str, worker_url: str) -> None:
        self.expected_pwd = expected_pwd
        self.worker_url = worker_url.rstrip("/")
        self.calls: list[tuple[str, str]] = []
        self.token = "s.9999999999.testsig"
        self.version = 1

    def post(self, url: str, json: dict | None = None, timeout: int = 20):  # noqa: A002
        self.calls.append(("POST", url))
        if url == f"{self.worker_url}/api/login":
            if (json or {}).get("password") == self.expected_pwd:
                return _FakeResponse(200, {"ok": True, "token": self.token, "expires_in": 43200})
            return _FakeResponse(403, {"ok": False, "error": "教程密码不正确"})
        return _FakeResponse(404, {"ok": False, "error": "Not found"})

    def get(self, url: str, headers: dict | None = None, timeout: int = 20):
        self.calls.append(("GET", url))
        if url == f"{self.worker_url}/api/catalog":
            auth = (headers or {}).get("Authorization", "")
            if auth != f"Bearer {self.token}":
                return _FakeResponse(401, {"ok": False, "error": "请先输入教程密码"})
            v = self.version
            self.version += 1
            return _FakeResponse(
                200,
                {
                    "ok": True,
                    "link_ttl_sec": 7200,
                    "items": [
                        {
                            "id": "mw_01_software_intro",
                            "section": "must_watch",
                            "priority": "required",
                            "order": 1,
                            "title": "【FlowCue说明】软件介绍",
                            "description": "简介",
                            "published_at": "2026-12-30",
                            "new_days": 7,
                            "duration": "21:24",
                            "tags": ["必看录屏"],
                            "stream_url": f"{self.worker_url}/v/videos/mw_01_software_intro.mp4?exp=9999999999&sig=sig{v}",
                        },
                        {
                            "id": "st_extra_new",
                            "section": "story_video",
                            "priority": "secondary",
                            "order": 99,
                            "title": "云端新增示例教程",
                            "description": "由 Worker 动态下发",
                            "published_at": "2026-12-31",
                            "new_days": 7,
                            "duration": "03:15",
                            "tags": [],
                            "stream_url": f"{self.worker_url}/v/videos/st_extra_new.mp4?exp=9999999999&sig=sig{v}",
                        },
                    ],
                },
            )
        return _FakeResponse(404, {"ok": False, "error": "Not found"})


class TestDuetNoNumpyAndTutorials(unittest.TestCase):
    def test_01_duet_viral_library_without_numpy(self):
        saved_numpy = sys.modules.get("numpy", "__MISSING__")
        saved_lib = sys.modules.pop("models.duet_viral_library", None)
        sys.modules["numpy"] = None  # type: ignore[assignment]
        try:
            dvl = importlib.import_module("models.duet_viral_library")
            black = Image.new("RGB", (160, 120), (0, 0, 0))
            img_a = Image.new("RGB", (160, 120), (30, 80, 160))
            da = ImageDraw.Draw(img_a)
            da.rectangle((15, 15, 95, 95), fill=(240, 200, 40))
            da.ellipse((70, 30, 145, 105), fill=(220, 60, 60))

            img_b = Image.new("RGB", (160, 120), (240, 240, 230))
            db = ImageDraw.Draw(img_b)
            db.polygon([(10, 110), (80, 10), (150, 110)], fill=(20, 140, 80))

            self.assertTrue(dvl.is_near_solid_frame(black))
            self.assertFalse(dvl.is_near_solid_frame(img_a))

            dh_a = dvl.compute_dhash_hex(img_a)
            dh_b = dvl.compute_dhash_hex(img_b)
            self.assertEqual(len(dh_a), 16)
            self.assertEqual(dvl.dhash_similarity(dh_a, dh_a), 1.0)
            self.assertLess(dvl.dhash_similarity(dh_a, dh_b), 0.95)

            hv_a = dvl.compute_hsv_hist(img_a)
            hv_b = dvl.compute_hsv_hist(img_b)
            self.assertEqual(len(hv_a), 32)
            self.assertAlmostEqual(sum(hv_a), 1.0, delta=0.02)
            self.assertGreater(dvl.hist_intersection(hv_a, hv_a), 0.98)
            self.assertLess(dvl.hist_intersection(hv_a, hv_b), 0.7)

            self.assertEqual(dvl.compute_image_similarity(black, black), 0.0)
            self.assertGreaterEqual(dvl.compute_image_similarity(img_a, img_a.copy()), 0.99)
            self.assertLess(dvl.compute_image_similarity(img_a, img_b), 0.65)
        finally:
            if saved_numpy == "__MISSING__":
                sys.modules.pop("numpy", None)
            else:
                sys.modules["numpy"] = saved_numpy
            if saved_lib is not None:
                sys.modules["models.duet_viral_library"] = saved_lib

    def test_02_tutorial_url_normalization(self):
        from models.tutorial_catalog_model import normalize_tutorial_url

        r1 = normalize_tutorial_url("https://example.workers.dev/v/videos/test.mp4?exp=123&sig=abc")
        self.assertEqual(r1["ok"], "1")
        self.assertEqual(r1["view_url"], "https://example.workers.dev/v/videos/test.mp4?exp=123&sig=abc")

        bad = normalize_tutorial_url("javascript:alert(1)")
        self.assertEqual(bad["ok"], "0")
        bad2 = normalize_tutorial_url("file:///C:/secret.txt")
        self.assertEqual(bad2["ok"], "0")

    def test_03_tutorial_worker_auth_sections_and_no_leaks(self):
        from models.tutorial_catalog_model import TutorialCatalogModel, is_tutorial_new

        pub = date(2026, 12, 1)
        item = {"published_at": pub.isoformat(), "new_days": 7}
        self.assertTrue(is_tutorial_new(item, today=pub)[0])
        self.assertTrue(is_tutorial_new(item, today=pub + timedelta(days=7))[0])
        self.assertFalse(is_tutorial_new(item, today=pub + timedelta(days=8))[0])

        worker_url = "https://mock-tutorials.example.workers.dev"
        fake_http = _FakeWorkerSession("unit-test-pass", worker_url)
        with tempfile.TemporaryDirectory() as tmp:
            model = TutorialCatalogModel(workspace_dir=tmp, worker_url=worker_url, session=fake_http)
            model.lock()
            groups = model.grouped_sections()
            self.assertEqual([g["id"] for g in groups], ["must_watch", "talking_head", "story_video"])
            by_id = {g["id"]: g for g in groups}
            self.assertEqual(by_id["must_watch"]["total_count"], 5)
            self.assertFalse(model.is_unlocked)
            self.assertEqual(model.folder_url, "")
            for it in model.list_tutorials():
                self.assertEqual(it["stream_url"], "")
                self.assertEqual(it["drive_file_id"], "")
            for mw in by_id["must_watch"]["items"]:
                self.assertTrue(mw["has_video"])
                self.assertTrue(mw["locked"])
                self.assertTrue(is_tutorial_new(mw, today=date(2026, 12, 30))[0])
            self.assertTrue(len(by_id["talking_head"]["primary_items"]) >= 3)
            self.assertTrue(len(by_id["talking_head"]["secondary_items"]) >= 3)
            self.assertTrue(len(by_id["story_video"]["primary_items"]) >= 3)
            self.assertTrue(len(by_id["story_video"]["secondary_items"]) >= 3)

            # Wrong password rejected
            self.assertFalse(model.unlock("wrong-password"))
            self.assertFalse(model.is_unlocked)
            self.assertEqual(model.last_status_code, 403)

            # Correct password unlocks and fetches signed URLs + dynamic cloud item
            self.assertTrue(model.unlock("unit-test-pass"))
            self.assertTrue(model.is_unlocked)
            unlocked_items = {x["id"]: x for x in model.list_tutorials()}
            self.assertIn("sig1", unlocked_items["mw_01_software_intro"]["stream_url"])
            self.assertFalse(unlocked_items["mw_01_software_intro"]["locked"])
            self.assertIn("st_extra_new", unlocked_items)

            # Refresh rotates signed URL
            self.assertTrue(model.refresh_catalog())
            refreshed_items = {x["id"]: x for x in model.list_tutorials()}
            self.assertIn("sig2", refreshed_items["mw_01_software_intro"]["stream_url"])

            # Lock clears session and all stream URLs
            model.lock()
            self.assertFalse(model.is_unlocked)
            self.assertEqual(model.list_tutorials()[0]["stream_url"], "")

            # Read-only official catalog
            with self.assertRaises(PermissionError):
                model.upsert_user_tutorial({"id": "th_04_quick_review", "title": "Test"})
            with self.assertRaises(PermissionError):
                model.delete_user_tutorial("mw_01_software_intro")

            # Shipped files must contain zero Drive links or vault ciphertexts
            root = Path(__file__).resolve().parent.parent
            for rel in ("assets/tutorials_catalog.json", "models/tutorial_catalog_model.py", "views/tutorial_tab.py", "cloudflare/tutorials-worker/src/index.ts"):
                txt = (root / rel).read_text(encoding="utf-8")
                self.assertNotIn("drive.google.com/file/d/1", txt, rel)
                self.assertNotIn("drive.google.com/drive/folders/1", txt, rel)
                self.assertNotIn("drive_url_enc", txt, rel)
            self.assertFalse((root / "models" / "_tutorial_builtin_data.py").exists())
            self.assertFalse((root / "services" / "tutorial_vault.py").exists())

    def test_04_tutorial_tab_widget_and_player_headless(self):
        import os
        os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
        from PyQt6.QtWidgets import QApplication, QFrame, QPushButton
        from views.tutorial_tab import TutorialPlayerDialog, TutorialTabWidget

        _app = QApplication.instance() or QApplication([])
        with tempfile.TemporaryDirectory() as tmp:
            tab = TutorialTabWidget(workspace_dir=tmp)
            self.assertFalse(hasattr(tab, "btn_open_folder"))
            self.assertFalse(hasattr(tab, "btn_add"))
            edit_btns = [b for b in tab.findChildren(QPushButton) if "✏️" in b.text() or "录入教程" in b.text()]
            self.assertEqual(edit_btns, [])
            self.assertTrue(hasattr(tab, "ed_password"))
            tab.model.lock()
            tab.reload()
            locked_btns = [b for b in tab.findChildren(QPushButton) if "输入密码后观看" in b.text()]
            self.assertEqual(len(locked_btns), 6)
            cards = tab.scroll_body.findChildren(QFrame, "tutorialCard")
            self.assertEqual(len(cards), 17)

            tab.set_filter("th_secondary")
            cards_th_s = tab.scroll_body.findChildren(QFrame, "tutorialCard")
            self.assertEqual(len(cards_th_s), 3)

            tab.set_filter("all")
            tab.ed_search.setText("Colab")
            cards_q = tab.scroll_body.findChildren(QFrame, "tutorialCard")
            self.assertEqual(len(cards_q), 1)

            dlg = TutorialPlayerDialog({"id": "mw_01_software_intro", "title": "测试播放", "duration": "01:00", "stream_url": ""}, tab.model, parent=tab)
            self.assertTrue(hasattr(dlg, "player"))
            self.assertTrue(hasattr(dlg, "video_widget"))
            dlg.close()
            dlg.deleteLater()
            tab.deleteLater()

    def test_05_gemini_extension_version_aligned(self):
        root = Path(__file__).resolve().parent.parent
        ver_ns: dict[str, object] = {}
        exec((root / "version.py").read_text(encoding="utf-8"), ver_ns)
        expected = str(ver_ns["__version__"])
        js = (root / "extension" / "injects" / "gemini-music-ui.js").read_text(encoding="utf-8")
        self.assertIn(f'const EXT_VERSION = "{expected}";', js)


if __name__ == "__main__":
    unittest.main()
