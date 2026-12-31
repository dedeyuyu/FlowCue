# -*- coding: utf-8 -*-
"""Tests for Google Drive large-file confirm-form bypass & gdown 6.x compatibility."""
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from services import ref_video_downloader as rvd


REAL_GDRIVE_VIRUS_SCAN_HTML = """<!DOCTYPE html><html><head><title>Google Drive - Virus scan warning</title></head>
<body><div class="uc-main"><div id="uc-text">
<p class="uc-warning-caption">Google Drive can't scan this file for viruses.</p>
<p class="uc-warning-subcaption"><span class="uc-name-size"><a href="/open?id=1zb9htDRk_WDpOq_YPndBbFOxM1zPuD66">1127盲女得以看见.mp4</a> (609M)</span></p>
<form id="download-form" action="https://drive.usercontent.google.com/download" method="get">
<input type="submit" id="uc-download-link" value="Download anyway"/>
<input type="hidden" name="id" value="1zb9htDRk_WDpOq_YPndBbFOxM1zPuD66">
<input type="hidden" name="export" value="download">
<input type="hidden" name="confirm" value="t">
<input type="hidden" name="uuid" value="54a6e17a-a787-4b10-adcb-c1cec657d57b">
</form></div></div></body></html>"""


class _FakeResp:
    def __init__(self, *, status_code=200, headers=None, text="", chunks=None, url=""):
        self.status_code = status_code
        self.headers = headers or {}
        self.text = text
        self._chunks = chunks or []
        self.url = url
        self.closed = False

    def iter_content(self, chunk_size=65536):
        for c in self._chunks:
            yield c

    def close(self):
        self.closed = True


class TestGdriveRefVideoDownload(unittest.TestCase):
    def test_parse_real_drive_usercontent_confirm_form(self):
        parsed = rvd._parse_gdrive_confirm_form(
            REAL_GDRIVE_VIRUS_SCAN_HTML,
            "https://drive.usercontent.google.com/download?id=1zb9htDRk_WDpOq_YPndBbFOxM1zPuD66&export=download",
        )
        self.assertIsNotNone(parsed)
        action, params = parsed
        self.assertEqual(action, "https://drive.usercontent.google.com/download")
        self.assertEqual(params.get("id"), "1zb9htDRk_WDpOq_YPndBbFOxM1zPuD66")
        self.assertEqual(params.get("export"), "download")
        self.assertEqual(params.get("confirm"), "t")
        self.assertEqual(params.get("uuid"), "54a6e17a-a787-4b10-adcb-c1cec657d57b")

    def test_detect_gdrive_html_errors(self):
        self.assertIn("登录", rvd._detect_gdrive_html_error("Sign in to continue", "https://accounts.google.com/ServiceLogin"))
        self.assertIn("权限", rvd._detect_gdrive_html_error("You need access to view this item"))
        self.assertIn("配额", rvd._detect_gdrive_html_error("Too many users have viewed or downloaded this file recently"))

    def test_safe_gdown_download_filters_removed_kwargs_and_guards_none_stderr(self):
        received = {}

        def fake_download(url=None, output=None, quiet=False, id=None, proxy=None):
            # Emulate pyinstaller windowed stderr write safety
            assert sys.stderr is not None
            received.update({"url": url, "output": output, "quiet": quiet, "id": id, "proxy": proxy})
            return output

        fake_mod = mock.MagicMock()
        fake_mod.download = fake_download

        orig_stderr = sys.stderr
        try:
            sys.stderr = None
            with mock.patch.dict(sys.modules, {"gdown": fake_mod}):
                out = rvd._safe_gdown_download(
                    id="abc123",
                    output="out.mp4",
                    quiet=True,
                    fuzzy=True,        # removed in gdown 6.x -> must be silently stripped!
                    retries=2,         # absent in fake signature -> must be silently stripped!
                    proxy=None,
                )
            self.assertEqual(out, "out.mp4")
            self.assertEqual(received["id"], "abc123")
            self.assertNotIn("fuzzy", received)
        finally:
            sys.stderr = orig_stderr

    def test_download_gdrive_direct_bypass_virus_scan_form(self):
        fake_mp4 = b"\x00\x00\x00\x18ftypmp42" + (b"\x11" * 8192)
        calls = []

        class _FakeSession:
            def __init__(self):
                self.headers = {}
                self.proxies = {}

            def __enter__(self):
                return self

            def __exit__(self, *args):
                return False

            def get(self, url, params=None, stream=True, timeout=None):
                calls.append((url, dict(params or {})))
                if len(calls) == 1:
                    return _FakeResp(
                        status_code=200,
                        headers={"Content-Type": "text/html; charset=utf-8"},
                        text=REAL_GDRIVE_VIRUS_SCAN_HTML,
                        url="https://drive.usercontent.google.com/download?id=1zb9htDRk_WDpOq_YPndBbFOxM1zPuD66&export=download",
                    )
                return _FakeResp(
                    status_code=200,
                    headers={
                        "Content-Type": "video/mp4",
                        "Content-Length": str(len(fake_mp4)),
                        "Content-Disposition": "attachment; filename*=UTF-8''test_video.mp4",
                    },
                    chunks=[fake_mp4],
                    url=url,
                )

        logs = []
        with tempfile.TemporaryDirectory() as td:
            with mock.patch("requests.Session", _FakeSession):
                p, err = rvd._download_gdrive(
                    "https://drive.google.com/file/d/1zb9htDRk_WDpOq_YPndBbFOxM1zPuD66/view?usp=drive_link",
                    Path(td),
                    progress_cb=logs.append,
                )
            self.assertEqual(err, "")
            self.assertIsNotNone(p)
            self.assertTrue(p.is_file())
            self.assertEqual(p.read_bytes(), fake_mp4)
            self.assertEqual(len(calls), 2)
            self.assertEqual(calls[1][1].get("confirm"), "t")
            self.assertEqual(calls[1][1].get("uuid"), "54a6e17a-a787-4b10-adcb-c1cec657d57b")

    def test_download_gdrive_falls_back_to_gdown_then_ytdlp(self):
        fake_mp4 = b"\x00\x00\x00\x18ftypmp42" + (b"\x22" * 8192)
        with tempfile.TemporaryDirectory() as td:
            td_path = Path(td)

            def fake_safe_gdown(**kwargs):
                out = Path(kwargs["output"])
                out.write_bytes(fake_mp4)
                return str(out)

            with mock.patch("requests.Session", side_effect=RuntimeError("network blip")), \
                 mock.patch.object(rvd, "_safe_gdown_download", side_effect=fake_safe_gdown):
                p, err = rvd._download_gdrive(
                    "https://drive.google.com/file/d/1zb9htDRk_WDpOq_YPndBbFOxM1zPuD66/view?usp=drive_link",
                    td_path,
                )
            self.assertEqual(err, "")
            self.assertIsNotNone(p)
            self.assertEqual(p.read_bytes(), fake_mp4)


if __name__ == "__main__":
    unittest.main()
