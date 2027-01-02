# -*- coding: utf-8 -*-
"""
Regression tests for 「📦 技能包」 (`models.skill_pack_model` + `views.skill_pack_tab`):
  1. Shared in-memory session between TutorialCatalogModel and SkillPackModel.
  2. Locked SkillPackModel exposes 0 items & empty bundle URL; wrong pwd rejected (403);
     right pwd fetches catalog + signed download URLs.
  3. Safe ZIP extraction (`download_and_extract`) works and strictly blocks Zip Slip (`../evil.txt`).
  4. Zero private skill names or passwords embedded in shipped client source files.
  5. Headless PyQt6 `SkillPackTabWidget` shows huge verbatim warning banner, 0 cards when locked,
     and renders skill cards + download-all buttons when unlocked.
"""
from __future__ import annotations

import io
import json
import os
import tempfile
import unittest
import zipfile
from pathlib import Path


class _FakeResp:
    def __init__(self, status_code: int, payload: dict | None = None, raw: bytes = b"") -> None:
        self.status_code = status_code
        self._payload = payload or {}
        if raw:
            self._raw = raw
            self.content = raw
        else:
            self._raw = json.dumps(self._payload).encode("utf-8")
            self.content = self._raw
        self.headers = {"content-length": str(len(self._raw))}

    def json(self) -> dict:
        return self._payload

    def iter_content(self, chunk_size: int = 65536):
        for i in range(0, len(self._raw), chunk_size):
            yield self._raw[i:i + chunk_size]

    def __enter__(self):
        return self

    def __exit__(self, *args):
        return False


def _make_zip_bytes(entries: dict[str, bytes]) -> bytes:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        for name, content in entries.items():
            zf.writestr(name, content)
    return buf.getvalue()


class _FakeSkillWorkerSession:
    def __init__(self, expected_pwd: str, worker_url: str) -> None:
        self.expected_pwd = expected_pwd
        self.worker_url = worker_url.rstrip("/")
        self.token = "s.9999999999.sharedsig"
        self.good_zip = _make_zip_bytes({"DemoSkill/SKILL.md": b"---\nname: DemoSkill\n---\n# Demo\n"})
        self.bad_zip = _make_zip_bytes({"../evil.txt": b"boom"})
        self.bundle_zip = _make_zip_bytes({
            "DemoSkill/SKILL.md": b"---\nname: DemoSkill\n---\n# Demo\n",
            "DemoSkill2/SKILL.md": b"---\nname: DemoSkill2\n---\n# Demo2\n",
        })

    def post(self, url: str, json: dict | None = None, timeout: int = 20):  # noqa: A002
        if url == f"{self.worker_url}/api/login":
            if (json or {}).get("password") == self.expected_pwd:
                return _FakeResp(200, {"ok": True, "token": self.token, "expires_in": 43200})
            return _FakeResp(403, {"ok": False, "error": "密码不正确"})
        return _FakeResp(404, {"ok": False, "error": "Not found"})

    def get(self, url: str, headers: dict | None = None, stream: bool = False, timeout: int = 20):
        auth = (headers or {}).get("Authorization", "")
        if url == f"{self.worker_url}/api/catalog":
            if auth != f"Bearer {self.token}":
                return _FakeResp(401, {"ok": False, "error": "未授权"})
            return _FakeResp(200, {"ok": True, "link_ttl_sec": 7200, "items": []})
        if url == f"{self.worker_url}/api/skills/catalog":
            if auth != f"Bearer {self.token}":
                return _FakeResp(401, {"ok": False, "error": "未授权"})
            return _FakeResp(200, {
                "ok": True,
                "updated_at": "2027-01-02",
                "total_count": 2,
                "bundle_filename": "All.zip",
                "bundle_size_bytes": len(self.bundle_zip),
                "bundle_download_url": f"{self.worker_url}/s/skills/all.zip?exp=9999999999&sig=ok",
                "link_ttl_sec": 7200,
                "categories": [
                    {"id": "story", "label": "故事"},
                    {"id": "tools", "label": "通用"},
                ],
                "items": [
                    {
                        "id": "sk_demo_1",
                        "order": 1,
                        "category": "story",
                        "folder_name": "DemoSkill",
                        "title": "DemoSkill",
                        "description": "示例技能一",
                        "file_count": 1,
                        "raw_size_bytes": 40,
                        "zip_size_bytes": len(self.good_zip),
                        "zip_filename": "DemoSkill.zip",
                        "download_url": f"{self.worker_url}/s/skills/demo1.zip?exp=9999999999&sig=ok",
                    },
                    {
                        "id": "sk_demo_2",
                        "order": 2,
                        "category": "tools",
                        "folder_name": "DemoSkill2",
                        "title": "DemoSkill2",
                        "description": "示例技能二",
                        "file_count": 1,
                        "raw_size_bytes": 40,
                        "zip_size_bytes": len(self.good_zip),
                        "zip_filename": "DemoSkill2.zip",
                        "download_url": f"{self.worker_url}/s/skills/demo2.zip?exp=9999999999&sig=ok",
                    },
                ],
            })
        if url.startswith(f"{self.worker_url}/s/skills/all.zip"):
            return _FakeResp(200, raw=self.bundle_zip)
        if url.startswith(f"{self.worker_url}/s/skills/demo1.zip"):
            return _FakeResp(200, raw=self.good_zip)
        if url.startswith(f"{self.worker_url}/s/skills/evil.zip"):
            return _FakeResp(200, raw=self.bad_zip)
        return _FakeResp(403, {"ok": False, "error": "Forbidden"})


class TestSkillPack(unittest.TestCase):
    def test_01_shared_session_and_auth_contract(self):
        from models.skill_pack_model import SkillPackModel
        from models.tutorial_catalog_model import TutorialCatalogModel

        url = "https://mock-skill.example.workers.dev"
        fake = _FakeSkillWorkerSession("test-pass-99", url)
        t_model = TutorialCatalogModel(worker_url=url, session=fake)
        s_model = SkillPackModel(worker_url=url, session=fake)

        t_model.lock()
        self.assertFalse(t_model.is_unlocked)
        self.assertFalse(s_model.is_unlocked)

        locked_snap = s_model.get_catalog_snapshot()
        self.assertFalse(locked_snap["unlocked"])
        self.assertEqual(locked_snap["items"], [])
        self.assertEqual(locked_snap["bundle_download_url"], "")

        # Wrong password rejected
        self.assertFalse(s_model.unlock("wrong"))
        self.assertEqual(s_model.last_status_code, 403)
        self.assertFalse(s_model.is_unlocked)

        # Unlocking via tutorials unlocks skill pack via shared session
        self.assertTrue(t_model.unlock("test-pass-99"))
        self.assertTrue(s_model.is_unlocked)
        self.assertTrue(s_model.ensure_catalog_loaded())
        snap = s_model.get_catalog_snapshot()
        self.assertEqual(len(snap["items"]), 2)
        self.assertTrue(snap["bundle_download_url"])

        # Locking via skill pack locks tutorials too
        s_model.lock()
        self.assertFalse(t_model.is_unlocked)
        self.assertFalse(s_model.is_unlocked)

    def test_02_safe_extract_and_zip_slip_block(self):
        from models.skill_pack_model import SkillPackModel

        url = "https://mock-skill-zip.example.workers.dev"
        fake = _FakeSkillWorkerSession("pw", url)
        model = SkillPackModel(worker_url=url, session=fake)

        with tempfile.TemporaryDirectory() as tmp:
            res = model.download_and_extract(f"{url}/s/skills/demo1.zip?exp=9999999999&sig=ok", tmp)
            self.assertTrue(res["ok"])
            self.assertEqual(res["folders"], ["DemoSkill"])
            self.assertEqual(res["file_count"], 1)
            self.assertTrue((Path(tmp) / "DemoSkill" / "SKILL.md").is_file())

            with self.assertRaises(ValueError):
                model.download_and_extract(f"{url}/s/skills/evil.zip?exp=9999999999&sig=ok", tmp)
            self.assertFalse((Path(tmp).parent / "evil.txt").exists())

    def test_03_no_private_skill_names_in_client_source(self):
        root = Path(__file__).resolve().parent.parent
        forbidden = [
            "StoryFlow-全流程总控",
            "StoryFlow-1-参考拆解与爆款剧本",
            "StoryFlow-3D-短片分析与直出关键帧",
            "AntiG_辅助使用SKILL",
            "Muse长视频总控规范",
            "口播视频视觉质检",
            "短视频标题图片制作",
        ]
        for rel in (
            "models/skill_pack_model.py",
            "views/skill_pack_tab.py",
            "v3_frontend/src/pages/SkillPackPage.tsx",
        ):
            txt = (root / rel).read_text(encoding="utf-8")
            for name in forbidden:
                self.assertNotIn(name, txt, f"{rel} leaked {name}")

    def test_04_skill_pack_tab_headless(self):
        os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
        from PyQt6.QtWidgets import QApplication, QFrame
        from models.skill_pack_model import SKILL_PACK_WARNING_TEXT, SkillPackModel
        from views.skill_pack_tab import SkillPackTabWidget

        _app = QApplication.instance() or QApplication([])
        url = "https://mock-skill-ui.example.workers.dev"
        fake = _FakeSkillWorkerSession("ui-pw", url)
        tab = SkillPackTabWidget()
        tab.model = SkillPackModel(worker_url=url, session=fake)
        tab.model.lock()
        tab.reload()

        # Huge verbatim warning banner always visible
        self.assertEqual(tab.lbl_warning_text.text(), SKILL_PACK_WARNING_TEXT)
        self.assertIn("严禁公开", tab.lbl_warning_title.text())
        self.assertIn("font-size: 18px", tab.lbl_warning_text.styleSheet())
        self.assertIn("font-size: 22px", tab.lbl_warning_title.styleSheet())

        # Locked state renders 0 skill cards
        self.assertEqual(tab.scroll_body.findChildren(QFrame, "skillPackCard"), [])

        # Unlocked state renders skill cards and download-all controls
        self.assertTrue(tab.model.unlock("ui-pw"))
        tab.reload()
        self.assertEqual(len(tab.scroll_body.findChildren(QFrame, "skillPackCard")), 2)
        self.assertFalse(tab.btn_download_all_install.isHidden())
        self.assertFalse(tab.btn_download_all_zip.isHidden())

        tab.model.lock()
        tab.deleteLater()


if __name__ == "__main__":
    unittest.main()
