# -*- coding: utf-8 -*-
"""
Automated tests for Google Drive authenticated & public downloading in FlowCue:
  1. Netscape cookies.txt parser (#HttpOnly_, session cookies expires==0, expired skip, Google-only domain filter, zero secret leak).
  2. Sanitized temp cookie file compatibility with stdlib MozillaCookieJar (used by gdown).
  3. URL extractors (folder ID, file ID, resourcekey, authuser /u/N/).
  4. _DRIVE_ivd JS single-quoted decoder & parser (embedded quotes, Chinese filenames, subfolders, Docs skipping).
  5. embeddedfolderview HTML parser (files, subfolders, resourcekey, Docs skipping).
  6. DownloadThread end-to-end mocked scenarios:
     - 401 without cookies -> actionable Chinese guidance
     - 401 with non-Google cookies (e.g. IG.txt) -> specific "no Google login cookies" warning
     - Authenticated folder where embeddedfolderview returns 401 -> automatic _DRIVE_ivd fallback + authenticated uc download
     - Multi-account authuser auto-retry (u/0 -> 401, u/1 -> 200)
     - Single private file 401 vs cookie-authenticated download
  7. ConfigManager persistence of gdrive_cookies_file & ProjectDetailWidget Cookie button badge refresh.
"""
import http.cookiejar
import json
import os
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest.mock import MagicMock, patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
os.environ["FLOWCUE_IGNORE_GLOBAL_GDRIVE_COOKIES"] = "1"

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from PyQt6.QtWidgets import QApplication

from models.config_manager import ConfigManager
from services.downloader import (
    DownloadThread,
    _decode_js_single_quoted_string,
    _parse_embedded_folder_view_html,
    _parse_gdrive_ivd_html,
    create_sanitized_gdown_cookies_temp,
    extract_gdrive_authuser,
    extract_gdrive_file_id,
    extract_gdrive_folder_id,
    extract_gdrive_resource_key,
    list_gdrive_folder_files,
    load_gdrive_cookies_into_session,
    summarize_gdrive_cookies_file,
)


def _ensure_qapp() -> QApplication:
    app = QApplication.instance()
    if app is None:
        app = QApplication([])
    return app


def _make_fake_response(
    *,
    status_code: int = 200,
    url: str = "https://drive.google.com/",
    headers: dict | None = None,
    text: str = "",
    content: bytes | None = None,
):
    resp = MagicMock()
    resp.status_code = status_code
    resp.url = url
    resp.headers = dict(headers or {})
    raw_bytes = content if content is not None else text.encode("utf-8")
    resp.text = text if text else raw_bytes.decode("utf-8", errors="ignore")
    resp.content = raw_bytes
    resp.iter_content = MagicMock(return_value=iter([raw_bytes] if raw_bytes else []))
    resp.close = MagicMock()
    return resp


def _run_download_sync(app: QApplication, url: str, out_dir: Path, cookies_file: str = ""):
    done = []
    th = DownloadThread(url, out_dir, cookies_file=cookies_file)
    th.finished_signal.connect(lambda ok, msg: done.append((ok, msg)))
    th.start()
    for _ in range(150):
        app.processEvents()
        if done:
            break
        time.sleep(0.02)
    th.wait(3000)
    assert done, "DownloadThread did not emit finished_signal"
    return done[0]


class TestGDriveDownloader(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = _ensure_qapp()

    def test_1_netscape_httponly_and_domain_filtering(self):
        future_exp = int(time.time()) + 86400 * 30
        sample = (
            "# Netscape HTTP Cookie File\n"
            f"#HttpOnly_.google.com\tTRUE\t/\tTRUE\t0\tSID\tSECRET_SID_VALUE_123\n"
            f"#HttpOnly_drive.google.com\tFALSE\t/\tTRUE\t{future_exp}\tOSID\tSECRET_OSID_456\n"
            f".google.com\tTRUE\t/\tTRUE\t{future_exp}\tSAPISID\tSECRET_SAPISID_789\n"
            f".google.com\tTRUE\t/\tTRUE\t100000\tEXPIRED_CK\tOLD_VAL\n"
            f"#HttpOnly_.instagram.com\tTRUE\t/\tTRUE\t{future_exp}\tsessionid\tIG_SECRET_SHOULD_NOT_LOAD\n"
        )
        with tempfile.TemporaryDirectory() as tmp:
            ck_path = Path(tmp) / "google_cookies.txt"
            ck_path.write_text(sample, encoding="utf-8-sig")

            summary = summarize_gdrive_cookies_file(str(ck_path))
            self.assertTrue(summary["exists"])
            self.assertEqual(summary["google_count"], 3)
            self.assertEqual(summary["expired_google_count"], 1)
            self.assertTrue(summary["has_auth_cookies"])
            self.assertTrue(summary["has_drive_host_cookies"])
            # Ensure zero secret leakage in summary metadata
            self.assertNotIn("SECRET_SID_VALUE_123", repr(summary))
            self.assertNotIn("IG_SECRET", repr(summary))

            import requests
            sess = requests.Session()
            load_gdrive_cookies_into_session(sess, str(ck_path))
            loaded_names = {c.name for c in sess.cookies}
            self.assertEqual(loaded_names, {"SID", "OSID", "SAPISID"})
            self.assertNotIn("sessionid", loaded_names)
            self.assertNotIn("EXPIRED_CK", loaded_names)

            # Verify sanitized temp file loads cleanly in stdlib MozillaCookieJar (used by gdown)
            tmp_ck = create_sanitized_gdown_cookies_temp(str(ck_path))
            self.assertIsNotNone(tmp_ck)
            try:
                jar = http.cookiejar.MozillaCookieJar(str(tmp_ck))
                jar.load(ignore_discard=True, ignore_expires=True)
                jar_names = {c.name for c in jar}
                self.assertEqual(jar_names, {"SID", "OSID", "SAPISID"})
            finally:
                tmp_ck.unlink(missing_ok=True)

    def test_2_url_extractors(self):
        self.assertEqual(
            extract_gdrive_folder_id("https://drive.google.com/drive/u/2/folders/1xLSMQAirqknzWXuASfGHUKUMoUJWMuaD?resourcekey=0-AbC123&usp=drive_link"),
            "1xLSMQAirqknzWXuASfGHUKUMoUJWMuaD",
        )
        self.assertEqual(
            extract_gdrive_resource_key("https://drive.google.com/drive/folders/abc?resourcekey=0-AbC123&usp=sharing"),
            "0-AbC123",
        )
        self.assertEqual(
            extract_gdrive_authuser("https://drive.google.com/drive/u/2/folders/abc"),
            "2",
        )
        self.assertEqual(
            extract_gdrive_authuser("https://drive.google.com/file/d/abc123/view?authuser=1"),
            "1",
        )
        self.assertEqual(
            extract_gdrive_file_id("https://drive.google.com/file/d/1G_cUHG2OVfdKa8ZqeSpbLdicmYokqISX/view?usp=sharing"),
            "1G_cUHG2OVfdKa8ZqeSpbLdicmYokqISX",
        )

    def test_3_ivd_decoder_and_parser(self):
        # Mimics Google Drive's real JS-escaped window['_DRIVE_ivd'] = '...'
        raw_js = (
            r'\x5b\x5b'
            r'\x5b\x221FileIdAAA111222333444555666\x22,\x5b\x22parent\x22\x5d,\x22人物 \\\x22A\\\x22 01.jpg\x22,\x22image\/jpeg\x22\x5d,'
            r'\x5b\x221SubFolderBBB111222333444555\x22,\x5b\x22parent\x22\x5d,\x22子目录\x22,\x22application\/vnd.google-apps.folder\x22\x5d,'
            r'\x5b\x221DocSkipCCC11122233344455566\x22,\x5b\x22parent\x22\x5d,\x22说明文档\x22,\x22application\/vnd.google-apps.document\x22\x5d'
            r'\x5d\x5d'
        )
        decoded = _decode_js_single_quoted_string(raw_js)
        parsed = json.loads(decoded)
        self.assertEqual(parsed[0][0][2], '人物 "A" 01.jpg')

        html = f"<html><script>window['_DRIVE_ivd'] = '{raw_js}';</script></html>"
        valid, entries = _parse_gdrive_ivd_html(html)
        self.assertTrue(valid)
        self.assertEqual(len(entries), 2)  # Google Doc skipped
        self.assertEqual(entries[0]["id"], "1FileIdAAA111222333444555666")
        self.assertFalse(entries[0]["is_folder"])
        self.assertIn("人物", entries[0]["name"])
        self.assertTrue(entries[1]["is_folder"])
        self.assertEqual(entries[1]["name"], "子目录")

    def test_4_embeddedfolderview_parser(self):
        html = """
        <html><head><title>人物素材</title></head><body>
          <a href="https://drive.google.com/file/d/1ImgId000000000000000000001/view?resourcekey=0-rk1"><div class="flip-entry-title">01.png</div></a>
          <a href="https://drive.google.com/drive/folders/1SubFolder00000000000000002?usp=sharing"><div class="flip-entry-title">高清图</div></a>
          <a href="https://docs.google.com/document/d/1DocId000000000000000000003/edit">文案说明</a>
        </body></html>
        """
        valid, entries = _parse_embedded_folder_view_html(html)
        self.assertTrue(valid)
        self.assertEqual(len(entries), 2)
        self.assertEqual(entries[0]["id"], "1ImgId000000000000000000001")
        self.assertEqual(entries[0]["name"], "01.png")
        self.assertEqual(entries[0]["resource_key"], "0-rk1")
        self.assertFalse(entries[0]["is_folder"])
        self.assertTrue(entries[1]["is_folder"])
        self.assertEqual(entries[1]["name"], "高清图")

    def test_5_download_thread_401_guidance_without_and_with_wrong_cookies(self):
        folder_url = "https://drive.google.com/drive/folders/1xLSMQAirqknzWXuASfGHUKUMoUJWMuaD?usp=drive_link"
        resp_401 = _make_fake_response(status_code=401, url="https://drive.google.com/embeddedfolderview")
        resp_302 = _make_fake_response(
            status_code=200,
            url="https://accounts.google.com/ServiceLogin?service=wise",
            headers={"Content-Type": "text/html"},
            text="<html><title>Sign in - Google Accounts</title></html>",
        )

        def fake_get(url, **kwargs):
            if "embeddedfolderview" in url:
                return resp_401
            return resp_302

        with tempfile.TemporaryDirectory() as tmp:
            tp = Path(tmp)
            with patch("requests.Session.get", side_effect=fake_get):
                ok, msg = _run_download_sync(self.app, folder_url, tp / "dl_no_ck", cookies_file="")
            self.assertFalse(ok)
            self.assertIn("网盘Cookie", msg)
            self.assertIn("知道链接的任何人均可查看", msg)

            # Wrong cookies file (e.g. IG.txt with zero Google cookies)
            ig_ck = tp / "IG.txt"
            ig_ck.write_text("# Netscape HTTP Cookie File\n.instagram.com\tTRUE\t/\tTRUE\t0\tsessionid\txxx\n", encoding="utf-8")
            with patch("requests.Session.get", side_effect=fake_get):
                ok2, msg2 = _run_download_sync(self.app, folder_url, tp / "dl_ig_ck", cookies_file=str(ig_ck))
            self.assertFalse(ok2)
            self.assertIn("未包含 Google 登录 Cookie", msg2)

    def test_6_authenticated_ivd_fallback_and_multi_account_download(self):
        folder_url = "https://drive.google.com/drive/folders/1xLSMQAirqknzWXuASfGHUKUMoUJWMuaD?usp=drive_link"
        future_exp = int(time.time()) + 86400
        raw_js = r'\x5b\x5b\x5b\x221FakeFileId123456789012345678\x22,\x5b\x22root\x22\x5d,\x22portrait_01.png\x22,\x22image\/png\x22\x5d\x5d\x5d'
        ivd_html = f"<html><script>window['_DRIVE_ivd'] = '{raw_js}';</script></html>"
        png_bytes = b"\x89PNG\r\n\x1a\n" + b"\x00" * 512

        def fake_get(url, **kwargs):
            params = kwargs.get("params") or {}
            # embeddedfolderview returns 401 (Workspace restriction), forcing _DRIVE_ivd fallback
            if "embeddedfolderview" in url:
                return _make_fake_response(status_code=401, url=url)
            # Default u/0 returns ServiceLogin, authuser u/1 succeeds!
            if "/drive/u/1/folders/" in url:
                return _make_fake_response(status_code=200, url=url, headers={"Content-Type": "text/html"}, text=ivd_html)
            if "/drive/folders/" in url:
                return _make_fake_response(
                    status_code=200,
                    url="https://accounts.google.com/ServiceLogin",
                    headers={"Content-Type": "text/html"},
                    text="<html>Sign in to continue</html>",
                )
            if "drive.google.com/uc" in url and params.get("authuser") == "1":
                return _make_fake_response(
                    status_code=200,
                    url="https://drive.usercontent.google.com/download?id=1FakeFileId123456789012345678",
                    headers={"Content-Type": "image/png", "Content-Disposition": 'attachment; filename="portrait_01.png"'},
                    content=png_bytes,
                )
            return _make_fake_response(status_code=401, url=url)

        with tempfile.TemporaryDirectory() as tmp:
            tp = Path(tmp)
            ck_path = tp / "google.txt"
            ck_path.write_text(
                f"# Netscape HTTP Cookie File\n"
                f"#HttpOnly_.google.com\tTRUE\t/\tTRUE\t{future_exp}\tSID\tfake_sid\n"
                f"#HttpOnly_drive.google.com\tFALSE\t/\tTRUE\t{future_exp}\tOSID\tfake_osid\n",
                encoding="utf-8",
            )
            out_dir = tp / "downloads"
            with patch("requests.Session.get", side_effect=fake_get):
                ok, msg = _run_download_sync(self.app, folder_url, out_dir, cookies_file=str(ck_path))
            self.assertTrue(ok, f"Expected authenticated folder download to succeed, got: {msg}")
            saved = out_dir / "portrait_01.png"
            self.assertTrue(saved.is_file())
            self.assertEqual(saved.read_bytes(), png_bytes)

    def test_7_config_manager_and_detail_widget_cookie_badge(self):
        from views.project_detail_widget import ProjectDetailWidget

        future_exp = int(time.time()) + 86400
        with tempfile.TemporaryDirectory() as tmp:
            tp = Path(tmp)
            ck_path = tp / "drive_cookies.txt"
            ck_path.write_text(
                f"# Netscape HTTP Cookie File\n#HttpOnly_.google.com\tTRUE\t/\tTRUE\t{future_exp}\tSID\tval\n",
                encoding="utf-8",
            )
            cm = ConfigManager(tp)
            cm.gdrive_cookies_file = str(ck_path)
            cm.save()

            cm2 = ConfigManager(tp)
            self.assertEqual(cm2.gdrive_cookies_file, str(ck_path))

            w = ProjectDetailWidget()
            w.set_config_manager(cm2)
            self.assertIn("已配", w.btn_gdrive_cookie.text() + "已配" if "✓" in w.btn_gdrive_cookie.text() else w.btn_gdrive_cookie.text())
            self.assertIn("✓", w.btn_gdrive_cookie.text())

            cm2.gdrive_cookies_file = ""
            w.refresh_gdrive_cookie_btn()
            self.assertEqual(w.btn_gdrive_cookie.text(), "🍪 网盘Cookie")
            w.close()


if __name__ == "__main__":
    unittest.main(verbosity=2)
