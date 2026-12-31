# -*- coding: utf-8 -*-
"""Tests for v2.1.62 GitHub updater web fallback, no-cache headers, dialog states, and badge persistence."""
import os
import sys
from pathlib import Path
from unittest.mock import patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from PyQt6.QtWidgets import QApplication, QGridLayout, QPushButton

from services import updater
from views.update_dialog import UpdateDialog

_APP_REF = QApplication.instance() or QApplication(sys.argv)


class _FakeResp:
    def __init__(self, status_code=200, text="", json_data=None, headers=None):
        self.status_code = status_code
        self.text = text
        self._json = json_data
        self.headers = dict(headers or {})

    def json(self):
        if self._json is None:
            raise ValueError("no json")
        return self._json


def test_check_update_falls_back_to_web_on_api_403():
    setup_sha = "a" * 64
    ext_sha = "b" * 64
    assets_html = f"""
    <ul>
      <li>
        <a href="/dedeyuyu/FlowCue/releases/download/v2.1.62/FlowCue-Setup-2.1.62.exe">setup</a>
        <span>sha256:{setup_sha}</span>
      </li>
      <li>
        <a href="/dedeyuyu/FlowCue/releases/download/v2.1.62/FlowCue-Extension.7z">ext</a>
        <span>sha256:{ext_sha}</span>
      </li>
    </ul>
    """
    tag_html = '<div class="markdown-body"><p>Muse graceful stop &amp; Colab packager</p></div>'

    calls = []

    def _fake_get(self, url, **kwargs):
        hdrs = kwargs.get("headers") or {}
        calls.append((url, hdrs, kwargs.get("allow_redirects")))
        assert "no-cache" in str(hdrs.get("Cache-Control", "")).lower()
        if url.startswith("https://api.github.com/"):
            return _FakeResp(403, json_data={"message": "API rate limit exceeded"})
        if url == updater.RELEASES_PAGE_URL and hdrs.get("Accept") == "application/json":
            return _FakeResp(200, json_data={"tag_name": "v2.1.62"})
        if url == f"{updater.RELEASES_BASE_URL}/expanded_assets/v2.1.62":
            return _FakeResp(200, text=assets_html)
        if url == f"{updater.RELEASES_BASE_URL}/tag/v2.1.62":
            return _FakeResp(200, text=tag_html)
        return _FakeResp(404)

    received = []
    with patch.object(updater.requests.Session, "get", _fake_get), \
         patch.object(updater, "__version__", "2.1.55"):
        th = updater.CheckUpdateThread()
        th.finished_signal.connect(received.append)
        th.run()

    assert len(received) == 1
    res = received[0]
    assert res["ok"] is True
    assert res["source"] == "web"
    assert res["version"] == "2.1.62"
    assert res["remote_newer"] is True
    assert res["has_update"] is True
    assert res["name"] == "FlowCue-Setup-2.1.62.exe"
    assert res["url"] == "https://github.com/dedeyuyu/FlowCue/releases/download/v2.1.62/FlowCue-Setup-2.1.62.exe"
    assert res["sha256"] == setup_sha
    assert res["ext_name"] == "FlowCue-Extension.7z"
    assert res["ext_url"] == "https://github.com/dedeyuyu/FlowCue/releases/download/v2.1.62/FlowCue-Extension.7z"
    assert res["ext_sha256"] == ext_sha
    assert "Muse graceful stop & Colab packager" in res["notes"]
    assert any(u.startswith("https://api.github.com/") for u, _, _ in calls)


def test_update_dialog_never_says_latest_when_remote_newer_without_exe():
    dlg = UpdateDialog(auto_check=False)
    try:
        dlg._on_checked({
            "ok": True,
            "has_update": False,
            "remote_newer": True,
            "version": "2.9.99",
            "notes": "release still uploading",
            "url": "",
            "size": 0,
            "ext_url": "",
            "error": "发现新版本，但发布页没有安装包（FlowCue-Setup-*.exe）。",
        })
        txt = dlg.lbl_status.text()
        assert "已是最新版本" not in txt
        assert "2.9.99" in txt
        assert "FlowCue-Setup-" in txt
        assert dlg.btn_update.isEnabled() is False
        assert dlg.btn_browser.isHidden() is False

        dlg._on_checked({
            "ok": True,
            "has_update": False,
            "remote_newer": False,
            "version": updater.__version__,
            "notes": "",
            "url": "",
            "size": 0,
            "ext_url": updater.FALLBACK_EXT_URL,
            "error": "",
        })
        txt_ok = dlg.lbl_status.text()
        assert "已是最新版本" in txt_ok
        assert f"当前 v{updater.__version__}" in txt_ok
        assert f"GitHub 最新 v{updater.__version__}" in txt_ok
    finally:
        dlg.close()


def test_main_window_update_badge_persists_across_layout():
    from views.main_window import MainWindow

    class _StubMW:
        _available_update_version = "2.1.62"
        _sidebar_collapsed = False
        btn_rules_config = QPushButton("统一设置")
        btn_template_config = QPushButton("预设")
        btn_mcp_config = QPushButton("MCP")
        btn_check_update = QPushButton("更新")
        btn_theme_toggle = QPushButton("暗色")
        sidebar_footer_grid = QGridLayout()

        @staticmethod
        def _cur_theme_mode():
            return "light"

    stub = _StubMW()
    stub._apply_update_badge_state = lambda: MainWindow._apply_update_badge_state(stub)

    MainWindow._layout_sidebar_footer_buttons(stub)
    assert stub.btn_check_update.text() == "🆕 v2.1.62"
    assert "#DC2626" in stub.btn_check_update.styleSheet()
    assert "2.1.62" in stub.btn_check_update.toolTip()

    stub._sidebar_collapsed = True
    MainWindow._layout_sidebar_footer_buttons(stub)
    assert stub.btn_check_update.text() == ""
    assert "#DC2626" in stub.btn_check_update.styleSheet()

    stub._sidebar_collapsed = False
    MainWindow._layout_sidebar_footer_buttons(stub)
    assert stub.btn_check_update.text() == "🆕 v2.1.62"
