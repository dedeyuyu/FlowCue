# -*- coding: utf-8 -*-
"""
v2.1.60 Muse Hosting Overhaul Verification Tests:
  1. Real PluginSidecarEngine asyncio WebSocket handshake + authenticated loopback binary HTTP media server
     (Origin/Host/Token/Path/Magic-Byte guards, atomic .part -> os.replace, clean stop() port release).
  2. 3 concurrent Muse browsers online/docked/probed/dispatching 8-image segments:
     reload_story_projects call count == 0, fast dispatch, zero Base64 payload for Muse, zero AttachThreadInput.
  3. Extension static contracts: muse-ui.js defaults to CDP nativeFileInputUpload & HTTP chunk upload & silent activation;
     flow-proxy.js skips global timer/rAF hijacking on muse.ai.
"""

import asyncio
import json
import os
import socket
import sys
import tempfile
import time
import urllib.parse
import urllib.request
import urllib.error
from pathlib import Path
from unittest.mock import patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from PIL import Image
from PyQt6.QtWidgets import QApplication


def _find_free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.bind(("127.0.0.1", 0))
        return int(s.getsockname()[1])


def _pump(app, ms: int = 30):
    deadline = time.monotonic() + ms / 1000.0
    while time.monotonic() < deadline:
        app.processEvents()
        time.sleep(0.005)
    app.processEvents()


def _http_req(url: str, *, method: str = "GET", headers: dict | None = None, data: bytes | None = None):
    req = urllib.request.Request(url, data=data, headers=headers or {}, method=method)
    try:
        with urllib.request.urlopen(req, timeout=5) as resp:
            return int(resp.status), resp.read(), dict(resp.headers)
    except urllib.error.HTTPError as e:
        return int(e.code), e.read(), dict(e.headers)


def test_1_sidecar_ws_and_authenticated_binary_http_media_server():
    import websockets
    from services.plugin_server import PluginServer

    app = QApplication.instance() or QApplication(sys.argv)
    ws_port = _find_free_port()
    ps = PluginServer(port=ws_port)
    ps.ports = [ws_port]

    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        ws_dir = root / "ws"
        outside_dir = root / "outside"
        ws_dir.mkdir(parents=True)
        outside_dir.mkdir(parents=True)

        ok_img = ws_dir / "ref1.png"
        secret_img = outside_dir / "private.png"
        Image.new("RGB", (64, 64), (20, 140, 220)).save(ok_img)
        Image.new("RGB", (32, 32), (220, 20, 20)).save(secret_img)
        ok_img_bytes = ok_img.read_bytes()

        ps.set_allowed_roots_provider(lambda: {"read_roots": [str(ws_dir)], "write_roots": [str(ws_dir)]})
        started = ps.start()
        assert started is True, "PluginSidecarEngine failed to start"
        try:
            media_url = ps.get_media_http_url()
            media_token = ps.get_media_token()
            assert media_url.startswith("http://127.0.0.1:"), f"Bad media_url: {media_url}"
            assert len(media_token) >= 24
            media_port = int(urllib.parse.urlparse(media_url).port)

            # 1a. Real WS handshake from https://muse.ai receives media_http_url + token
            # Run WS client on a worker thread while Qt main thread pumps _inbound_ready_signal
            ws_err: list[BaseException] = []
            def _ws_thread_fn():
                async def _ws_checks():
                    async with websockets.connect(f"ws://127.0.0.1:{ws_port}", origin="https://muse.ai") as ws:
                        raw_hello = await asyncio.wait_for(ws.recv(), timeout=5)
                        hello = json.loads(raw_hello)
                        assert hello["type"] == "server_hello"
                        assert hello["media_http_url"] == media_url
                        assert hello["media_token"] == media_token
                        assert hello["caps"]["binary_media_http"] is True
                        # Fast-path ping -> pong works off GUI thread
                        await ws.send(json.dumps({"type": "ping"}))
                        pong = json.loads(await asyncio.wait_for(ws.recv(), timeout=5))
                        assert pong["type"] == "pong"

                    # 1b. Untrusted localhost Origin rejected with HTTP 403
                    rejected = False
                    try:
                        async with websockets.connect(f"ws://127.0.0.1:{ws_port}", origin="http://localhost:3000"):
                            pass
                    except Exception as exc:
                        rejected = ("403" in str(exc)) or ("Forbidden" in str(exc)) or ("InvalidStatus" in type(exc).__name__)
                    assert rejected, "Expected localhost Origin to be rejected with HTTP 403"
                try:
                    asyncio.run(_ws_checks())
                except BaseException as exc:
                    ws_err.append(exc)

            import threading as _th
            wt = _th.Thread(target=_ws_thread_fn, daemon=True)
            wt.start()
            deadline = time.monotonic() + 8.0
            while wt.is_alive() and time.monotonic() < deadline:
                app.processEvents()
                time.sleep(0.005)
            wt.join(timeout=1.0)
            assert not wt.is_alive(), "WS check thread hung"
            if ws_err:
                raise ws_err[0]

            # 1c. HTTP GET /api/media/local_image security & binary correctness
            q_ok = urllib.parse.urlencode({"path": str(ok_img)})
            q_sec = urllib.parse.urlencode({"path": str(secret_img)})
            code, _, _ = _http_req(f"{media_url}/api/media/local_image?{q_ok}")
            assert code == 403, f"Missing token must be 403, got {code}"
            code, _, _ = _http_req(f"{media_url}/api/media/local_image?{q_ok}", headers={"X-FlowCue-Token": "wrong-token"})
            assert code == 403, f"Bad token must be 403, got {code}"
            code, _, _ = _http_req(
                f"{media_url}/api/media/local_image?{q_ok}",
                headers={"X-FlowCue-Token": media_token, "Host": "evil.example.com"},
            )
            assert code == 403, f"Non-loopback Host must be 403, got {code}"
            code, _, _ = _http_req(
                f"{media_url}/api/media/local_image?{q_sec}",
                headers={"X-FlowCue-Token": media_token},
            )
            assert code == 403, f"Outside-root image must be 403, got {code}"
            code, body, hdrs = _http_req(
                f"{media_url}/api/media/local_image?{q_ok}",
                headers={"X-FlowCue-Token": media_token},
            )
            assert code == 200 and body == ok_img_bytes, f"Expected 200 exact binary image, got {code}, {len(body)}B"

            # 1d. HTTP POST /api/media/save_video rejects <350KB mascot & invalid head for muse, accepts valid >=360KB MP4
            out_dir = ws_dir / "videos"
            out_mp4 = out_dir / "seg1.mp4"
            q_save = urllib.parse.urlencode({"target_path": str(out_mp4), "platform": "muse"})
            mascot_mp4 = b"\x00\x00\x00\x18ftypmp42" + b"\x00" * (160 * 1024)
            code, _, _ = _http_req(
                f"{media_url}/api/media/save_video?{q_save}",
                method="POST",
                headers={"X-FlowCue-Token": media_token, "Content-Type": "application/octet-stream"},
                data=mascot_mp4,
            )
            assert code == 400 and not out_mp4.exists(), f"Muse mascot <350KB must be rejected, got {code}"

            bad_head = b"<html>error page</html>" + b"x" * (380 * 1024)
            code, _, _ = _http_req(
                f"{media_url}/api/media/save_video?{q_save}",
                method="POST",
                headers={"X-FlowCue-Token": media_token, "Content-Type": "application/octet-stream"},
                data=bad_head,
            )
            assert code == 400 and not out_mp4.exists(), f"Non-MP4 header must be rejected, got {code}"

            valid_mp4 = b"\x00\x00\x00\x18ftypmp42\x00\x00\x00\x00mp42isom" + b"\xaa" * (370 * 1024)
            code, body, _ = _http_req(
                f"{media_url}/api/media/save_video?{q_save}",
                method="POST",
                headers={"X-FlowCue-Token": media_token, "Content-Type": "application/octet-stream"},
                data=valid_mp4,
            )
            res = json.loads(body.decode("utf-8"))
            assert code == 200 and res.get("success") is True and out_mp4.read_bytes() == valid_mp4
            assert not list(out_dir.glob("*.part")), "Leftover .part file found after save_video"

            # 1e. HTTP POST /api/media/video_chunk streams multi-chunk valid MP4 atomically
            chunk_mp4 = out_dir / "seg2.mp4"
            q_start = urllib.parse.urlencode({"phase": "start", "upload_id": "m_chk_1", "target_path": str(chunk_mp4), "platform": "muse"})
            code, body, _ = _http_req(f"{media_url}/api/media/video_chunk?{q_start}", method="POST", headers={"X-FlowCue-Token": media_token})
            assert code == 200 and json.loads(body)["success"] is True

            mid = len(valid_mp4) // 2
            for part in (valid_mp4[:mid], valid_mp4[mid:]):
                q_ck = urllib.parse.urlencode({"phase": "chunk", "upload_id": "m_chk_1"})
                code, body, _ = _http_req(
                    f"{media_url}/api/media/video_chunk?{q_ck}",
                    method="POST",
                    headers={"X-FlowCue-Token": media_token, "Content-Type": "application/octet-stream"},
                    data=part,
                )
                assert code == 200 and json.loads(body)["success"] is True

            q_fin = urllib.parse.urlencode({"phase": "finish", "upload_id": "m_chk_1"})
            code, body, _ = _http_req(f"{media_url}/api/media/video_chunk?{q_fin}", method="POST", headers={"X-FlowCue-Token": media_token})
            assert code == 200 and json.loads(body)["success"] is True
            assert chunk_mp4.read_bytes() == valid_mp4
            assert not list(out_dir.glob("*.part")), "Leftover .part file found after video_chunk"
        finally:
            ps.stop()
            _pump(app, 20)

        # 1f. Confirm both WS and HTTP ports are released after stop()
        for p in (ws_port, media_port):
            with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
                s.settimeout(0.3)
                assert s.connect_ex(("127.0.0.1", p)) != 0, f"Port {p} still listening after stop()"


def test_2_three_muse_concurrency_zero_rescan_zero_base64_no_attach_input():
    from models.browser_manager_model import BrowserManagerModel
    from models.config_manager import ConfigManager
    from models.story_project_model import STORY_PLATFORM_MUSE, set_story_segment_engine
    from services.browser_dock_manager import get_browser_dock_manager
    from services.plugin_server import PluginServer
    from views.story_video_tab import StoryVideoTabWidget

    app = QApplication.instance() or QApplication(sys.argv)
    ps = PluginServer(port=0)

    class _FakeSock:
        def __init__(self):
            self.sent = []
        def sendTextMessage(self, s):
            self.sent.append(json.loads(s))
        def isValid(self):
            return True
        def close(self):
            pass

    dock = get_browser_dock_manager()
    prev_dock_enabled = dock.enabled
    try:
        dock.configure(enabled=True)
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            ws_dir = root / "ws"
            story_root = root / "stories"
            ws_dir.mkdir(parents=True)
            cm = ConfigManager(ws_dir)
            cm.story_root_dir = str(story_root)
            cm.save()

            proj_dir = story_root / "01_三窗Muse压测"
            for i in range(1, 5):
                sd = proj_dir / f"EP01_SC01_SEG{i:02d}_10s_镜头{i}"
                sd.mkdir(parents=True)
                for k in range(1, 9):
                    Image.new("RGB", (64, 64), (30 * i % 255, 25 * k % 255, 160)).save(sd / f"img_{k}.png")
                (sd / "prompt.txt").write_text(f"温柔阳光教堂故事镜头{i} @image1 @image2", encoding="utf-8")
                set_story_segment_engine(proj_dir, sd.name, platform=STORY_PLATFORM_MUSE, duration=10)

            bm = BrowserManagerModel(ws_dir)
            socks = {}
            for i in range(1, 4):
                prof = bm.add_profile({
                    "browser_kind": "brave",
                    "exe_path": r"C:\Fake\brave.exe",
                    "user_data_dir": r"C:\Fake\MUSE_UD",
                    "profile_dir": f"MUSE_{i}",
                    "instance_id": f"FC-MS{i:02d}",
                    "group": "Muse组",
                })
                sk = _FakeSock()
                cid = f"FC-MS{i:02d}@muse"
                socks[cid] = sk
                ps.clients[sk] = {
                    "client_id": cid,
                    "instance_id": f"FC-MS{i:02d}",
                    "instance_name": f"MUSE_{i}",
                    "launch_profile_id": prof["id"],
                    "platform": "muse",
                    "secondary_tab": False,
                    "logged_in": True,
                    "page_ready": True,
                    "free_quota_available": True,
                    "layout_verified": True,
                    "socket": sk,
                }

            class _MW:
                def __init__(self):
                    self.workspace_dir = str(ws_dir)
                    self.config_manager = cm
                    self.browser_manager_model = bm
                    self.browser_manager_tab = None
                    self.active_workspace = None
                    self.template_manager = None
                    self.detail_widget = None
                def get_all_workspaces(self): return []
                def update_plugin_status_ui(self): pass

            tab = StoryVideoTabWidget(ps, cm, _MW())
            try:
                tab.reload_story_projects(from_watcher=False)
                tab._set_all_checked(True)
                _pump(app, 20)

                cnt = tab.on_rh_allocate(all_checked=True, silent=True)
                assert cnt >= 3, f"Expected >=3 Muse tasks allocated, got {cnt}"

                # Spy on reload_story_projects and AttachThreadInput during active hosting
                reload_calls = []
                orig_reload = tab.reload_story_projects
                def _spy_reload(*a, **kw):
                    reload_calls.append((a, kw))
                    return orig_reload(*a, **kw)
                tab.reload_story_projects = _spy_reload

                attach_calls = []
                from services import browser_closer as bc
                orig_attach = getattr(bc.user32, "AttachThreadInput", None) if os.name == "nt" else None
                def _spy_attach(*a, **kw):
                    attach_calls.append(a)
                    return 0

                ctx = patch.object(bc.user32, "AttachThreadInput", side_effect=_spy_attach) if orig_attach is not None else patch("builtins.id", wraps=id)
                with ctx:
                    tab.on_rh_start_run(silent=True)
                    t0 = time.perf_counter()
                    tab._dispatch_next_rh_task()
                    dispatch_ms = (time.perf_counter() - t0) * 1000.0
                    # Simulate Muse task 1 entering generating -> clears focus baton so 2 & 3 dispatch
                    first_task = next(t for t in tab.rh_tasks if t.get("status") == "已发送")
                    ps.hosted_event_signal.emit({
                        "type": "hosted_task_status",
                        "client_id": first_task["cid"],
                        "message": {"batch_id": first_task["batch_id"], "platform": "muse", "status": "generating", "phase": "generating"},
                    })
                    tab._dispatch_next_rh_task()
                    # Verify zero Base64 image_data_url in send_tasks_to_client for Muse
                    sample_sent = ps.send_tasks_to_client(
                        "FC-MS01@muse",
                        "ms_zero_b64",
                        [{"platform": "muse", "local_image_path": str(proj_dir / "EP01_SC01_SEG01_10s_镜头1" / "img_1.png")}],
                    )
                    assert sample_sent is True
                    last_batch = next(m for m in reversed(socks["FC-MS01@muse"].sent) if m.get("type") == "execute_tasks")
                    assert "image_data_url" not in last_batch["tasks"][0], "Muse execute_tasks must skip Base64 pre-encoding!"

                    # Scheduling count & pop must NOT trigger reload_story_projects
                    _ = tab._count_unassigned_pending_segments_for_platform(STORY_PLATFORM_MUSE)
                    _ = tab._count_pending_segments_for_platform(STORY_PLATFORM_MUSE)
                    _ = tab._pop_next_unallocated_pending_tasks(STORY_PLATFORM_MUSE, limit=1)

                    # Complete first segment while remaining stay in-flight -> lightweight update, zero full reload
                    tab._handle_muse_task_success(first_task, {"saved_path": first_task["target_video_path"]}, batch_id=first_task["batch_id"])
                    assert first_task["status"] == "完成"

                print(f"[perf] single _dispatch_next_rh_task = {dispatch_ms:.2f}ms")
                assert dispatch_ms < 40.0, f"Dispatch too slow: {dispatch_ms:.2f}ms"
                assert len(reload_calls) == 0, f"reload_story_projects must NOT be called during active hosting! calls={len(reload_calls)}"
                assert len(attach_calls) == 0, f"AttachThreadInput must NEVER be called! calls={len(attach_calls)}"
            finally:
                tab.cleanup()
                tab.close()
    finally:
        dock.configure(enabled=prev_dock_enabled)
        ps.stop()


def test_3_extension_static_contracts():
    muse_js = (ROOT / "extension" / "injects" / "muse-ui.js").read_text(encoding="utf-8")
    proxy_js = (ROOT / "extension" / "injects" / "flow-proxy.js").read_text(encoding="utf-8")
    bg_js = (ROOT / "extension" / "background.js").read_text(encoding="utf-8")
    iso_js = (ROOT / "extension" / "content-isolated.js").read_text(encoding="utf-8")
    manifest = json.loads((ROOT / "extension" / "manifest.json").read_text(encoding="utf-8"))
    import version as _ver

    assert manifest["version"] == _ver.__version__
    assert f'BG_SCRIPT_VERSION = "{_ver.__version__}"' in bg_js
    assert f'MUSE_SCRIPT_VERSION = "{_ver.__version__}"' in muse_js

    # Upload channel order: CDP nativeFileInputUpload MUST come before DataTransfer fallback in uploadMuseImagesInOrder
    fn_start = muse_js.index("async function uploadMuseImagesInOrder")
    fn_end = muse_js.index("function buildMuseWrappedPrompt", fn_start)
    upload_body = muse_js[fn_start:fn_end]
    assert upload_body.index("nativeFileInputUpload") < upload_body.index("new DataTransfer()")

    # Video upload channel order: HTTP chunk upload MUST come before WS fallback in uploadBlobToDesktopTarget
    v_start = muse_js.index("async function uploadBlobToDesktopTarget")
    v_body = muse_js[v_start:v_start + 6000]
    assert v_body.index("uploadVideoChunkHttp") < v_body.index("desktopVideoChunkSender({")

    # Silent activation in activateMuseWindow
    a_start = muse_js.index("async function activateMuseWindow")
    a_end = muse_js.index("function sendToExtension", a_start)
    act_body = muse_js[a_start:a_end]
    assert "ensureTabActiveSilent" in act_body

    # Actions allowlisted in content-isolated.js and implemented in background.js
    for act in ("ensureTabActiveSilent", "fetchDesktopLocalImage", "saveRemoteVideoToDesktopHttp", "uploadVideoChunkHttp"):
        assert f'"{act}"' in iso_js, f"{act} missing from content-isolated.js"
        assert f'message.action === "{act}"' in bg_js, f"{act} missing from background.js"

    # flow-proxy.js guards global timer & rAF hijacking behind !_isMuseHost
    assert "const _isMuseHost =" in proxy_js
    assert "if (!_isMuseHost) {" in proxy_js
    assert proxy_js.index("if (!_isMuseHost) {") < proxy_js.index("window.setTimeout = function")
    assert proxy_js.index("if (!_isMuseHost) {") < proxy_js.index("window.setInterval = function")
    assert "if (origRAF && !_isMuseHost) {" in proxy_js
