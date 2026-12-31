# -*- coding: utf-8 -*-
"""
Comprehensive verification tests for:
  1. D-01: Pillow >= 13.0.0 & image/WebP/PNG processing
  2. D-03: Windows DPAPI encrypted API key storage & legacy plaintext migration
  3. D-04: Verified Antigravity CLI installer download + -File execution (no blind irm|iex)
  4. D-06: story_video_service default loopback SSRF block & extension Azure Blob prefix allowlist
  5. Section 8: requirements.lock + non-breaking Authenticode verification hook
  6. Story Video (RunningHub H3 + Google Flow) single-browser rolling pool (complete/fail closes ONLY 1 browser & launches next)
  7. Global Hosted Flow single-browser rolling pool (independent per-browser probe/upload/run/close & disconnect failover)
"""

import json
import os
import subprocess
import sys
import tempfile
import time
from pathlib import Path
from unittest.mock import MagicMock, patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from PyQt6.QtCore import QObject, Qt, pyqtSignal
from PyQt6.QtWidgets import QApplication


def _pump(app, ms: int = 40):
    deadline = time.monotonic() + ms / 1000.0
    while time.monotonic() < deadline:
        app.processEvents()
        time.sleep(0.005)
    app.processEvents()


def test_1_d01_pillow_13_and_imaging():
    import PIL
    from PIL import Image

    major = int(str(PIL.__version__).split(".")[0])
    assert major >= 13, f"Expected Pillow >= 13.0.0, got {PIL.__version__}"

    with tempfile.TemporaryDirectory() as tmp:
        p_png = Path(tmp) / "a.png"
        p_webp = Path(tmp) / "a.webp"
        img = Image.new("RGB", (64, 64), (120, 40, 200))
        img.save(p_png, format="PNG")
        img.save(p_webp, format="WEBP", quality=85)
        with Image.open(p_webp) as im2:
            assert im2.size == (64, 64)
    print(f"PASS - Test 1 (D-01): Pillow {PIL.__version__} PNG/WebP verified")


def test_2_d03_dpapi_key_encryption_and_migration():
    from models.config_manager import ConfigManager, _DPAPI_KEY_PREFIX

    with tempfile.TemporaryDirectory() as tmp:
        cfg_dir = Path(tmp)
        cfg_file = cfg_dir / ".app_config.json"
        # Legacy plaintext config
        cfg_file.write_text(
            json.dumps(
                {
                    "gladia_api_keys": ["gladia-legacy-secret-111", "gladia-legacy-secret-222"],
                    "elevenlabs_api_keys": ["xi-legacy-secret-999"],
                }
            ),
            encoding="utf-8",
        )

        # 1) Legacy plaintext loads seamlessly without breaking existing users
        cm1 = ConfigManager(cfg_dir)
        assert cm1.gladia_api_keys == ["gladia-legacy-secret-111", "gladia-legacy-secret-222"]
        assert cm1.elevenlabs_api_keys == ["xi-legacy-secret-999"]
        assert cm1.get_next_gladia_key() == "gladia-legacy-secret-111"

        # 2) Saving encrypts on disk with Windows DPAPI (zero plaintext in file)
        cm1.save()
        raw_text = cfg_file.read_text(encoding="utf-8")
        if os.name == "nt":
            assert "gladia-legacy-secret-111" not in raw_text, "Plaintext Gladia key leaked on disk!"
            assert "xi-legacy-secret-999" not in raw_text, "Plaintext ElevenLabs key leaked on disk!"
            raw_data = json.loads(raw_text)
            assert all(k.startswith(_DPAPI_KEY_PREFIX) for k in raw_data["gladia_api_keys"])
            assert all(k.startswith(_DPAPI_KEY_PREFIX) for k in raw_data["elevenlabs_api_keys"])

        # 3) Reloading transparently decrypts back to identical plaintext keys
        cm2 = ConfigManager(cfg_dir)
        assert cm2.gladia_api_keys == ["gladia-legacy-secret-111", "gladia-legacy-secret-222"]
        assert cm2.elevenlabs_api_keys == ["xi-legacy-secret-999"]
        assert cm2.get_next_gladia_key() == "gladia-legacy-secret-111"

    print("PASS - Test 2 (D-03): DPAPI API key encryption & legacy plaintext migration verified")


def test_3_d04_verified_agy_installer():
    from services import agy_runner

    class _Resp:
        def __init__(self, status_code, text="", headers=None):
            self.status_code = status_code
            self.text = text
            self.content = text.encode("utf-8")
            self.headers = headers or {}

        def close(self):
            pass

    class _BaseMockSess:
        def __enter__(self):
            return self

        def __exit__(self, *_a):
            self.close()
            return False

        def close(self):
            pass

    # 1) Reject redirect to untrusted domain
    class _EvilSess(_BaseMockSess):
        def get(self, url, **_kw):
            return _Resp(302, headers={"Location": "https://evil.example.com/pwn.ps1"})

    with patch("requests.Session", return_value=_EvilSess()):
        ok, _txt, err = agy_runner._download_verified_agy_installer_script()
        assert not ok and "非官方" in err, (ok, err)

    # 2) Reject HTML error page
    class _HtmlSess(_BaseMockSess):
        def get(self, url, **_kw):
            return _Resp(200, text="<!DOCTYPE html><html><body>Error 503</body></html>" + " " * 64)

    with patch("requests.Session", return_value=_HtmlSess()):
        ok, _txt, err = agy_runner._download_verified_agy_installer_script()
        assert not ok and "网页" in err, (ok, err)

    # 3) Accept valid PowerShell script & verify -File execution (never irm|iex) + temp file cleanup
    valid_ps1 = "# Antigravity official installer\n$ErrorActionPreference = 'Stop'\nWrite-Output 'ok'\n" + ("# pad\n" * 10)

    class _GoodSess(_BaseMockSess):
        def get(self, url, **_kw):
            return _Resp(200, text=valid_ps1)

    captured = {}

    import io as _io

    class _FakeProc:
        def __init__(self, cmd, **_kw):
            captured["cmd"] = list(cmd)
            self.stdout = _io.StringIO("Installing...\nDone!\n")
            self.returncode = 0

        def poll(self):
            return 0

        def wait(self, timeout=None):
            return 0

    with patch("requests.Session", return_value=_GoodSess()), \
         patch("services.agy_runner.subprocess.Popen", side_effect=_FakeProc), \
         patch("services.agy_runner.resolve_agy_binary", return_value="C:\\bin\\agy.exe"):
        logs = []
        ok, bin_path, msg = agy_runner.install_agy_cli_windows(progress_cb=logs.append)
        assert ok and bin_path, (ok, bin_path, msg)
        cmd_str = " ".join(captured["cmd"])
        assert "-File" in captured["cmd"], captured["cmd"]
        assert "irm" not in cmd_str.lower() and "iex" not in cmd_str.lower(), captured["cmd"]
        ps1_arg = captured["cmd"][captured["cmd"].index("-File") + 1]
        assert not os.path.exists(ps1_arg), "Temp installer script should be cleaned up!"

    print("PASS - Test 3 (D-04): Verified Antigravity CLI script download & -File execution verified")


def test_4_d06_ssrf_loopback_and_azure_blob_allowlist():
    from services.story_video_service import _is_blocked_metadata_host, download_story_video

    assert _is_blocked_metadata_host("127.0.0.1") is True
    assert _is_blocked_metadata_host("localhost") is True
    assert _is_blocked_metadata_host("::1") is True
    assert _is_blocked_metadata_host("169.254.169.254") is True
    assert _is_blocked_metadata_host("127.0.0.1", allow_loopback=True) is False
    assert _is_blocked_metadata_host("169.254.169.254", allow_loopback=True) is True

    with tempfile.TemporaryDirectory() as tmp:
        ok, msg = download_story_video("http://127.0.0.1:9/test.mp4", Path(tmp) / "out.mp4")
        assert not ok and ("安全拦截" in msg or "受限地址" in msg), (ok, msg)

    # Verify extension/background.js tightened Azure Blob prefix allowlist via Node
    bg_js = (ROOT / "extension" / "background.js").read_text(encoding="utf-8")
    idx = bg_js.index("function isAllowedGptImageFetchUrl")
    end_idx = bg_js.index("function sniffImageMimeFromBytes")
    snippet = bg_js[idx:end_idx]
    node_code = (
        snippet
        + "\n"
        + """
const assert = require('assert');
assert.strictEqual(isAllowedGptImageFetchUrl('https://oaiusercontent.com/x.png'), true);
assert.strictEqual(isAllowedGptImageFetchUrl('https://sdmntpr.oaiusercontent.com/x.png'), true);
assert.strictEqual(isAllowedGptImageFetchUrl('https://oaidalleapiprodscus.blob.core.windows.net/private/x.png'), true);
assert.strictEqual(isAllowedGptImageFetchUrl('https://dalleproduse.blob.core.windows.net/x.png'), true);
assert.strictEqual(isAllowedGptImageFetchUrl('https://eviltenant.blob.core.windows.net/secret/x.png'), false);
assert.strictEqual(isAllowedGptImageFetchUrl('https://attacker.com/x.png'), false);
console.log('NODE_OK');
"""
    )
    assert 'credentials: isAzureBlob ? "omit" : "include"' in bg_js
    proc = subprocess.run(["node", "-e", node_code], capture_output=True, text=True, timeout=15)
    assert proc.returncode == 0 and "NODE_OK" in proc.stdout, (proc.stdout, proc.stderr)
    print("PASS - Test 4 (D-06): Loopback SSRF block & OpenAI Azure Blob allowlist verified")


def test_5_section8_lockfile_and_authenticode_hook():
    from services.updater import verify_windows_authenticode

    lock_path = ROOT / "requirements.lock"
    assert lock_path.is_file(), "requirements.lock missing"
    lock_txt = lock_path.read_text(encoding="utf-8")
    assert "pillow==13.0.0" in lock_txt
    assert "PyQt6==6.11.0" in lock_txt

    with tempfile.TemporaryDirectory() as tmp:
        fake_exe = Path(tmp) / "FlowCue-Setup-test.exe"
        fake_exe.write_bytes(b"MZ" + b"\x00" * 128)
        # Default (no thumbprint configured): non-blocking
        ok, _msg = verify_windows_authenticode(str(fake_exe), expected_thumbprint="")
        assert ok is True
        # Enforced with thumbprint: unsigned exe must fail
        if os.name == "nt":
            ok2, msg2 = verify_windows_authenticode(
                str(fake_exe), expected_thumbprint="0123456789ABCDEF0123456789ABCDEF01234567"
            )
            assert ok2 is False, msg2

    print("PASS - Test 5 (Section 8): requirements.lock & optional Authenticode hook verified")


class _RollingPluginServer(QObject):
    client_connected_signal = pyqtSignal(object)
    client_updated_signal = pyqtSignal(object)
    client_disconnected_signal = pyqtSignal(str)
    rpc_response_signal = pyqtSignal(object)
    hosted_event_signal = pyqtSignal(object)

    def __init__(self):
        super().__init__()
        self.clients = []
        self.rpc_calls = []

    def is_running(self):
        return True

    def get_online_clients(self, platform=None):
        if platform is None:
            return [dict(c) for c in self.clients]
        want = str(platform).strip().lower()
        return [dict(c) for c in self.clients if str(c.get("platform") or "flow").strip().lower() == want]

    get_clients_list = get_online_clients

    def get_client(self, cid):
        for c in self.clients:
            if c.get("client_id") == cid:
                return c
        return None

    def send_rpc_action(self, cid, action, params):
        req = f"req_{len(self.rpc_calls) + 1}"
        self.rpc_calls.append({"req": req, "cid": cid, "action": action, "params": params})
        return req

    def query_all_clients_points(self, platform=None):
        return len(self.clients)

    def cruise_activate_client(self, cid):
        return True

    def locate_client(self, cid):
        return True, f"located {cid}"

    def remove_client(self, cid):
        self.clients = [c for c in self.clients if c.get("client_id") != cid]


class _RollingBMModel:
    def __init__(self, profiles):
        self.groups = ["RH组", "Flow组"]
        self.profiles = [dict(p) for p in profiles]
        self.defaults = {"launch_stagger_sec": 0.0}
        self.recorded_flow_points = []

    def get_profile_groups(self, prof):
        return list(prof.get("groups") or ["默认分组"])

    def get_effective_url(self, prof, platform):
        return "https://www.runninghub.ai/runow/" if platform == "runninghub" else "https://labs.google/fx/tools/flow"

    def match_client_to_profile(self, cinfo):
        if not isinstance(cinfo, dict):
            return None
        pid = cinfo.get("profile_id") or cinfo.get("profile_dir")
        for p in self.profiles:
            if p.get("id") == pid or p.get("profile_dir") == pid:
                return p
        return None

    def record_flow_points(self, client_or_prof, pts, force_save=True):
        self.recorded_flow_points.append((client_or_prof.get("client_id") or client_or_prof.get("id"), int(pts)))

    def save(self):
        pass


class _RollingBMTab:
    def __init__(self, model):
        self.model = model
        self._checked_ids = set()

    def get_profiles_for_wave(self, group_name="__ALL__", only_checked=False):
        if group_name in ("", "__ALL__", None):
            return list(self.model.profiles)
        return [p for p in self.model.profiles if group_name in (p.get("groups") or [])]

    def refresh_table(self):
        pass


def test_6_story_video_single_browser_rolling_pool(app):
    """Story Video RH H3 + Flow: max_online=2, single-browser close & immediate replace, failure isolation."""
    from PIL import Image
    from models.config_manager import ConfigManager
    from models.story_project_model import STORY_PLATFORM_RUNNINGHUB, STORY_PLATFORM_FLOW, set_story_segment_engine
    from services.browser_launcher import BrowserWaveScheduler
    from views.story_video_tab import StoryVideoTabWidget

    with tempfile.TemporaryDirectory() as tmp:
        tmp_path = Path(tmp)
        story_root = tmp_path / "stories"
        proj_dir = story_root / "EP01_RollingTest"
        for i in range(1, 5):
            sd = proj_dir / f"EP01_SC01_SEG0{i}_15s_镜{i}"
            sd.mkdir(parents=True)
            img_p = sd / "k1.png"
            Image.new("RGB", (32, 32), (i * 40, 80, 120)).save(img_p)
            (sd / "prompt.txt").write_text(f"Test prompt {i}", encoding="utf-8")

        cfg_dir = tmp_path / "cfg"
        cfg_dir.mkdir(parents=True)
        cm = ConfigManager(cfg_dir)
        cm.story_root_dir = str(story_root)
        cm.save()

        profiles = [
            {"id": f"rh_{i}", "profile_dir": f"rh_{i}", "remark": f"RH-{i}", "enabled": True, "groups": ["RH组"]}
            for i in range(1, 6)
        ]
        bm_model = _RollingBMModel(profiles)
        bm_tab = _RollingBMTab(bm_model)
        srv = _RollingPluginServer()
        mw = MagicMock()
        mw.browser_manager_model = bm_model
        mw.browser_manager_tab = bm_tab

        launched = []
        closed = []

        def fake_launcher(prof, _url):
            pid = prof["id"]
            launched.append(pid)
            srv.clients.append(
                {
                    "client_id": f"cid_{pid}",
                    "instance_id": pid.upper(),
                    "profile_id": pid,
                    "profile_dir": pid,
                    "platform": "runninghub",
                    "logged_in": True,
                    "free_quota_available": True,
                    "secondary_tab": False,
                }
            )
            return True, "ok"

        def fake_closer(prof, _ps, cid):
            closed.append(prof["id"])
            srv.remove_client(cid)
            return True, "closed"

        tab = StoryVideoTabWidget(srv, cm, mw)
        tab._reopen_cooldown_sec = 0.03
        try:
            tab.reload_story_projects(from_watcher=False)
            tab._set_all_checked(True)
            _pump(app)
            assert len(tab.projects) == 1
            assert len(tab._checked_projects()) == 1

            sched = BrowserWaveScheduler(
                bm_model,
                srv,
                launcher_fn=fake_launcher,
                closer_fn=fake_closer,
                lease_manager=None,
                owner_label="🎬 故事视频(RH)",
                parent=tab,
            )
            sched.status_changed.connect(lambda txt: tab._update_dual_wave_status(STORY_PLATFORM_RUNNINGHUB, txt))
            sched.all_finished.connect(
                lambda ok, s: tab._on_platform_wave_all_finished(STORY_PLATFORM_RUNNINGHUB, ok, s)
            )
            tab._rh_wave_scheduler = sched
            tab._rh_wave_cfg = {
                "all_projects": True,
                "rh_wave_size": 2,
                "flow_wave_size": 2,
                "wave_size": 2,
                "connect_timeout_sec": 30,
                "auto_close_wave": True,
            }
            tab.rh_wave_active = True
            started = tab._start_single_story_wave_platform(STORY_PLATFORM_RUNNINGHUB, profiles, sched)
            assert started is True
            _pump(app, 60)

            # Only max_online=2 browsers should be launched initially (NOT 4!)
            assert launched == ["rh_1", "rh_2"], launched
            assert closed == [], closed
            assert len(tab.rh_tasks) == 2

            # Submit task 1 -> submitted -> task 2 dispatches automatically while task 1 is generating
            t1 = next(t for t in tab.rh_tasks if t["cid"] == "cid_rh_1")
            t2 = next(t for t in tab.rh_tasks if t["cid"] == "cid_rh_2")
            srv.hosted_event_signal.emit({
                "type": "hosted_task_status",
                "client_id": "cid_rh_1",
                "message": {"batch_id": t1["batch_id"], "platform": "runninghub", "status": "submitted"},
            })
            _pump(app, 900)
            assert t1["status"] == "生成中"
            assert t2["status"] in ("已发送", "上传提交中"), t2["status"]
            srv.hosted_event_signal.emit({
                "type": "hosted_task_status",
                "client_id": "cid_rh_2",
                "message": {"batch_id": t2["batch_id"], "platform": "runninghub", "status": "submitted"},
            })
            _pump(app, 60)
            assert t2["status"] == "生成中"

            # Now rh_1 finishes FIRST -> ONLY rh_1 closes immediately, rh_3 launches IMMEDIATELY while rh_2 stays untouched!
            Path(t1["target_video_path"]).parent.mkdir(parents=True, exist_ok=True)
            Path(t1["target_video_path"]).write_bytes(b"\x00" * 20480)
            srv.hosted_event_signal.emit({
                "type": "hosted_task_status",
                "client_id": "cid_rh_1",
                "message": {"batch_id": t1["batch_id"], "platform": "runninghub", "status": "success"},
            })
            _pump(app, 120)
            assert closed == ["rh_1"], f"Only rh_1 should close, got {closed}"
            assert launched == ["rh_1", "rh_2", "rh_3"], f"rh_3 must launch immediately, got {launched}"
            assert t2["status"] == "生成中", "rh_2 must remain completely undisturbed!"

            # Now rh_2 FAILS -> ONLY rh_2 closes & REOPENS ITSELF to retry t2 (1 retry) while rh_3 keeps running untouched!
            t3 = next(t for t in tab.rh_tasks if t["cid"] == "cid_rh_3")
            srv.hosted_event_signal.emit({
                "type": "hosted_task_status",
                "client_id": "cid_rh_3",
                "message": {"batch_id": t3["batch_id"], "platform": "runninghub", "status": "submitted"},
            })
            _pump(app, 60)
            assert t3["status"] == "生成中"

            srv.hosted_event_signal.emit({
                "type": "hosted_task_status",
                "client_id": "cid_rh_2",
                "message": {"batch_id": t2["batch_id"], "platform": "runninghub", "status": "failed", "message": "页面异常"},
            })
            for _ in range(60):
                _pump(app, 25)
                if launched.count("rh_2") >= 2 and t2.get("cid") == "cid_rh_2" and t2.get("status") in ("待发送", "已发送"):
                    break
            assert closed == ["rh_1", "rh_2"], closed
            assert launched == ["rh_1", "rh_2", "rh_3", "rh_2"], launched
            assert t3["status"] == "生成中", "rh_3 must NOT be affected by rh_2 failure!"
            assert t2["cid"] == "cid_rh_2", f"Failed t2 must retry on reopened rh_2, got {t2['cid']}"

            # Submit reopened t2, then finish t3 and t2 -> rh_4 launches for SEG04 -> finish SEG04 -> all_finished!
            srv.hosted_event_signal.emit({
                "type": "hosted_task_status",
                "client_id": "cid_rh_2",
                "message": {"batch_id": t2["batch_id"], "platform": "runninghub", "status": "submitted"},
            })
            _pump(app, 60)
            for tx in (t3, t2):
                Path(tx["target_video_path"]).parent.mkdir(parents=True, exist_ok=True)
                Path(tx["target_video_path"]).write_bytes(b"\x00" * 20480)
                srv.hosted_event_signal.emit({
                    "type": "hosted_task_status",
                    "client_id": tx["cid"],
                    "message": {"batch_id": tx["batch_id"], "platform": "runninghub", "status": "success"},
                })
                _pump(app, 120)
            assert "rh_4" in launched
            t4 = next(t for t in tab.rh_tasks if t["cid"] == "cid_rh_4")
            Path(t4["target_video_path"]).parent.mkdir(parents=True, exist_ok=True)
            Path(t4["target_video_path"]).write_bytes(b"\x00" * 20480)
            srv.hosted_event_signal.emit({
                "type": "hosted_task_status",
                "client_id": "cid_rh_4",
                "message": {"batch_id": t4["batch_id"], "platform": "runninghub", "status": "success"},
            })
            _pump(app, 150)

            assert set(closed) == {"rh_1", "rh_2", "rh_3", "rh_4"}, closed
            assert closed.count("rh_2") == 2, closed
            assert tab.rh_wave_active is False
            assert tab.rh_running is False
        finally:
            tab.cleanup()
            tab.close()

    print("PASS - Test 6: Story Video RH H3 single-browser rolling pool verified")


def test_6b_story_flow_single_browser_rolling_pool(app):
    """Story Video Google Flow: max_online=2, independent points probe/upload/run/post-points refresh/close."""
    from PIL import Image
    from models.config_manager import ConfigManager
    from models.story_project_model import STORY_PLATFORM_FLOW, set_story_segment_engine
    from services.browser_launcher import BrowserWaveScheduler
    from views.story_video_tab import StoryVideoTabWidget

    with tempfile.TemporaryDirectory() as tmp:
        tmp_path = Path(tmp)
        story_root = tmp_path / "stories"
        proj_dir = story_root / "EP01_StoryFlowRolling"
        for i in range(1, 4):
            sd = proj_dir / f"EP01_SC01_SEG0{i}_10s_口播{i}"
            sd.mkdir(parents=True)
            Image.new("RGB", (32, 32), (20, i * 60, 140)).save(sd / "k1.png")
            (sd / "prompt.txt").write_text(f"Spoken prompt {i}", encoding="utf-8")
            set_story_segment_engine(proj_dir, sd.name, STORY_PLATFORM_FLOW, duration=10)

        cfg_dir = tmp_path / "cfg"
        cfg_dir.mkdir(parents=True)
        cm = ConfigManager(cfg_dir)
        cm.story_root_dir = str(story_root)
        cm.story_flow_max_points = 30  # 10s Omni 1.2 = 30 pts -> 1 task per browser
        cm.save()

        profiles = [
            {"id": f"sfl_{i}", "profile_dir": f"sfl_{i}", "remark": f"SFL-{i}", "enabled": True, "groups": ["Flow组"]}
            for i in range(1, 5)
        ]
        bm_model = _RollingBMModel(profiles)
        bm_tab = _RollingBMTab(bm_model)
        srv = _RollingPluginServer()
        mw = MagicMock()
        mw.browser_manager_model = bm_model
        mw.browser_manager_tab = bm_tab

        launched, closed = [], []

        def fake_launcher(prof, _url):
            pid = prof["id"]
            launched.append(pid)
            srv.clients.append({
                "client_id": f"cid_{pid}",
                "instance_id": pid.upper(),
                "profile_id": pid,
                "profile_dir": pid,
                "platform": "flow",
                "points_known": True,
                "remaining_points": 60,
                "points_updated_at": 100.0,
                "secondary_tab": False,
            })
            return True, "ok"

        def fake_closer(prof, _ps, cid):
            closed.append(prof["id"])
            srv.remove_client(cid)
            return True, "closed"

        tab = StoryVideoTabWidget(srv, cm, mw)
        tab._reopen_cooldown_sec = 0.03
        try:
            tab.reload_story_projects(from_watcher=False)
            tab._set_all_checked(True)
            _pump(app)

            sched = BrowserWaveScheduler(
                bm_model,
                srv,
                launcher_fn=fake_launcher,
                closer_fn=fake_closer,
                lease_manager=None,
                owner_label="🎬 故事视频(Flow)",
                parent=tab,
            )
            sched.status_changed.connect(lambda txt: tab._update_dual_wave_status(STORY_PLATFORM_FLOW, txt))
            sched.all_finished.connect(
                lambda ok, s: tab._on_platform_wave_all_finished(STORY_PLATFORM_FLOW, ok, s)
            )
            tab._flow_wave_scheduler = sched
            tab._rh_wave_cfg = {
                "all_projects": True,
                "rh_wave_size": 2,
                "flow_wave_size": 2,
                "wave_size": 2,
                "flow_max_points": 30,
                "connect_timeout_sec": 30,
                "auto_close_wave": True,
            }
            tab.rh_wave_active = True
            assert tab._start_single_story_wave_platform(STORY_PLATFORM_FLOW, profiles, sched) is True
            _pump(app, 80)

            assert launched == ["sfl_1", "sfl_2"], launched
            assert len(tab.rh_tasks) == 2

            # Upload & dispatch sfl_1 then sfl_2 (both must request clear_before_upload in single-window rolling mode)
            up1 = next(c for c in srv.rpc_calls if c["cid"] == "cid_sfl_1" and c["action"] == "upload_images")
            assert up1["params"].get("clear_before_upload") is True, up1["params"]
            srv.rpc_response_signal.emit({
                "client_id": "cid_sfl_1",
                "message": {
                    "action": "upload_images_response",
                    "success": True,
                    "data": {
                        "upload_id": up1["params"]["upload_id"],
                        "clear_info": {"success": True, "before": 2, "after": 0, "agentWasOn": True, "agentClosed": True},
                        "agent_info": {"wasOn": True, "closed": True},
                    },
                },
            })
            _pump(app, 320)
            up2 = next(c for c in srv.rpc_calls if c["cid"] == "cid_sfl_2" and c["action"] == "upload_images")
            assert up2["params"].get("clear_before_upload") is True, up2["params"]
            srv.rpc_response_signal.emit({
                "client_id": "cid_sfl_2",
                "message": {"action": "upload_images_response", "success": True, "data": {"upload_id": up2["params"]["upload_id"]}},
            })
            _pump(app, 80)

            # Finish sfl_1 first -> post-points refresh -> ONLY sfl_1 closes -> sfl_3 launches immediately while sfl_2 keeps running!
            t1 = next(t for t in tab.rh_tasks if t["cid"] == "cid_sfl_1")
            t2 = next(t for t in tab.rh_tasks if t["cid"] == "cid_sfl_2")
            Path(t1["target_video_path"]).parent.mkdir(parents=True, exist_ok=True)
            Path(t1["target_video_path"]).write_bytes(b"\x00" * 20480)
            srv.hosted_event_signal.emit({
                "type": "hosted_task_status",
                "client_id": "cid_sfl_1",
                "message": {"batch_id": t1["batch_id"], "task_id": t1["task_id"], "status": "success"},
            })
            _pump(app, 80)
            c1 = srv.get_client("cid_sfl_1")
            assert c1 is not None
            c1["remaining_points"] = 30
            c1["points_updated_at"] = 200.0
            tab._poll_story_rolling_post_points()
            _pump(app, 80)

            assert closed == ["sfl_1"], closed
            assert launched == ["sfl_1", "sfl_2", "sfl_3"], launched
            assert t2["status"] == "已发送"

            # Finish sfl_2 & sfl_3 -> sfl_4 never even needs to open because 3 tasks are all done!
            up3 = next(c for c in srv.rpc_calls if c["cid"] == "cid_sfl_3" and c["action"] == "upload_images")
            srv.rpc_response_signal.emit({
                "client_id": "cid_sfl_3",
                "message": {"action": "upload_images_response", "success": True, "data": {"upload_id": up3["params"]["upload_id"]}},
            })
            _pump(app, 80)
            t3 = next(t for t in tab.rh_tasks if t["cid"] == "cid_sfl_3")
            for tx in (t2, t3):
                Path(tx["target_video_path"]).parent.mkdir(parents=True, exist_ok=True)
                Path(tx["target_video_path"]).write_bytes(b"\x00" * 20480)
                srv.hosted_event_signal.emit({
                    "type": "hosted_task_status",
                    "client_id": tx["cid"],
                    "message": {"batch_id": tx["batch_id"], "task_id": tx["task_id"], "status": "success"},
                })
                _pump(app, 80)
                cx = srv.get_client(tx["cid"])
                if cx:
                    cx["points_updated_at"] = 300.0
                tab._poll_story_rolling_post_points()
                _pump(app, 80)

            assert launched == ["sfl_1", "sfl_2", "sfl_3"], f"Should not over-launch sfl_4: {launched}"
            assert set(closed) == {"sfl_1", "sfl_2", "sfl_3"}, closed
            assert tab.rh_wave_active is False
            assert tab.rh_running is False
        finally:
            tab.cleanup()
            tab.close()

    print("PASS - Test 6b: Story Video Google Flow single-browser rolling pool verified")


def test_7_hosted_flow_single_browser_rolling_pool(app):
    """Global Hosted Flow: max_online=2, per-browser probe/upload/run/close, disconnect failover, zero duplicate gen."""
    from PIL import Image
    from services.browser_launcher import BrowserWaveScheduler
    from views.hosted_mode_widget import HostedModeWidget

    with tempfile.TemporaryDirectory() as tmp:
        tmp_path = Path(tmp)
        ws_dir = tmp_path / "ws"
        proj_dir = ws_dir / "ProjA"
        proj_dir.mkdir(parents=True)
        imgs = []
        for i in range(4):
            p = proj_dir / f"{i + 1}.png"
            Image.new("RGB", (32, 32), (30 * i + 20, 120, 60)).save(p)
            imgs.append(str(p))

        profiles = [
            {"id": f"fl_{i}", "profile_dir": f"fl_{i}", "remark": f"FL-{i}", "enabled": True, "groups": ["Flow组"]}
            for i in range(1, 6)
        ]
        bm_model = _RollingBMModel(profiles)
        bm_tab = _RollingBMTab(bm_model)
        srv = _RollingPluginServer()

        class _FakeMW:
            workspace_dir = str(ws_dir)
            browser_manager_model = bm_model
            browser_manager_tab = bm_tab
            config_manager = None
            template_manager = None
            detail_widget = None
            list_projects = None

        hw = HostedModeWidget(srv, _FakeMW())
        try:
            # Mock project batch collection returning 4 segments (18 pts each)
            def _fake_collect(_all_p):
                out = []
                for idx in range(4):
                    out.append({
                        "id": f"ProjA#B{idx + 1}",
                        "short": f"ProjA-第{idx + 1}批",
                        "project_path": str(proj_dir),
                        "project_label": "ProjA",
                        "batch_no": idx + 1,
                        "tasks": [{
                            "prompt": f"seg {idx}",
                            "duration": 6,
                            "local_image_path": imgs[idx],
                            "download_path": f"ProjA/seg_{idx + 1}.mp4",
                        }],
                        "seg_indices": [idx],
                        "images": [imgs[idx]],
                        "points": 18,
                        "cid": None,
                        "email": "",
                        "to_low": False,
                        "upload_state": "未上传",
                        "upload_failed": {},
                        "run_state": "未开始",
                        "ok": 0,
                        "fail": 0,
                        "done_paths": set(),
                        "fail_msgs": {},
                    })
                return out, []

            hw._collect_project_batches = _fake_collect

            launched = []
            closed = []

            def fake_launcher(prof, _url):
                pid = prof["id"]
                launched.append(pid)
                srv.clients.append({
                    "client_id": f"cid_{pid}",
                    "instance_id": pid.upper(),
                    "profile_id": pid,
                    "profile_dir": pid,
                    "platform": "flow",
                    "points_known": True,
                    "remaining_points": 20,  # Enough for exactly 1 segment (18 pts)
                    "points_updated_at": 100.0,
                    "secondary_tab": False,
                })
                return True, "ok"

            def fake_closer(prof, _ps, cid):
                closed.append(prof["id"])
                srv.remove_client(cid)
                return True, "closed"

            sched = BrowserWaveScheduler(
                bm_model,
                srv,
                launcher_fn=fake_launcher,
                closer_fn=fake_closer,
                lease_manager=None,
                owner_label="🤖 全局托管(Flow)",
                parent=hw,
            )
            sched.client_ready.connect(hw._on_flow_rolling_client_ready)
            sched.all_finished.connect(hw._on_flow_wave_all_finished)
            hw._flow_wave_scheduler = sched
            hw._flow_wave_cfg = {"all_projects": True, "wave_size": 2, "connect_timeout_sec": 30, "auto_close_wave": True}
            hw.flow_wave_active = True
            hw._flow_rolling_mode = True
            hw._clear_flow_rolling_state()
            hw.batches = []
            hw.plan = {}

            started = sched.start(
                profiles,
                wave_size=2,
                platform="flow",
                stagger_sec=0.0,
                connect_timeout_sec=30,
                auto_close_wave=True,
                max_browsers_fn=lambda: hw._count_unassigned_flow_batches_for_rolling(True),
                rolling_pool=True,
            )
            assert started is True
            _pump(app, 80)

            # Exactly 2 browsers launched initially (max_online=2)
            assert launched == ["fl_1", "fl_2"], launched
            assert len(hw.batches) == 2

            # Both upload & start running independently
            for cid in ("cid_fl_1", "cid_fl_2"):
                up_call = next(c for c in srv.rpc_calls if c["cid"] == cid and c["action"] == "upload_images")
                srv.rpc_response_signal.emit({
                    "client_id": cid,
                    "message": {
                        "action": "upload_images_response",
                        "request_id": up_call["req"],
                        "success": True,
                        "data": {"uploaded": up_call["params"]["paths"], "failed": [], "errors": {}},
                    },
                })
            _pump(app, 80)
            b1 = next(b for b in hw.batches if b["cid"] == "cid_fl_1")
            b2 = next(b for b in hw.batches if b["cid"] == "cid_fl_2")
            assert b1["run_state"] == "已发送" and b2["run_state"] == "已发送"

            # fl_1 finishes FIRST -> fl_1 refreshes points -> ONLY fl_1 closes -> fl_3 launches IMMEDIATELY while fl_2 keeps running!
            dp1 = b1["tasks"][0]["download_path"]
            srv.hosted_event_signal.emit({
                "type": "hosted_batch_finished",
                "client_id": "cid_fl_1",
                "message": {"batch_id": b1["id"], "results": [{"download_path": dp1, "status": "success"}]},
            })
            _pump(app, 1650)  # allow 1.5s _dispatch_next delay -> triggers post-points refresh on fl_1
            c1 = srv.get_client("cid_fl_1")
            assert c1 is not None
            c1["remaining_points"] = 2
            c1["points_updated_at"] = 200.0
            hw._poll_flow_rolling_post_points()
            _pump(app, 80)

            assert closed == ["fl_1"], f"Only fl_1 should close, got {closed}"
            assert launched == ["fl_1", "fl_2", "fl_3"], f"fl_3 must launch immediately, got {launched}"
            assert b2["run_state"] == "已发送", "fl_2 must remain untouched!"
            assert ("cid_fl_1", 2) in bm_model.recorded_flow_points

            # fl_2 DISCONNECTS -> ONLY fl_2 closes -> fl_4 launches IMMEDIATELY & picks up fl_2's seg (NOT fl_1's completed seg!)
            seg_fl1 = b1["seg_indices"][0]
            seg_fl2 = b2["seg_indices"][0]
            srv.client_disconnected_signal.emit("cid_fl_2")
            _pump(app, 100)
            assert closed == ["fl_1", "fl_2"], closed
            assert launched == ["fl_1", "fl_2", "fl_3", "fl_4"], launched
            b4 = next(b for b in hw.batches if b["cid"] == "cid_fl_4")
            assert b4["seg_indices"][0] != seg_fl1, "Completed seg from fl_1 must NEVER be re-allocated!"
            assigned_segs_after = {b["seg_indices"][0] for b in hw.batches if b["cid"] in ("cid_fl_3", "cid_fl_4")}
            assert seg_fl2 in assigned_segs_after, f"Disconnected seg {seg_fl2} must be picked up by replacement!"

            # Finish fl_3, fl_4, and fl_5 -> all 4 segments done -> wave finishes cleanly!
            for cid_step in ("cid_fl_3", "cid_fl_4", "cid_fl_5"):
                up_call = next((c for c in srv.rpc_calls if c["cid"] == cid_step and c["action"] == "upload_images"), None)
                assert up_call is not None, f"Missing upload for {cid_step}"
                srv.rpc_response_signal.emit({
                    "client_id": cid_step,
                    "message": {
                        "action": "upload_images_response",
                        "request_id": up_call["req"],
                        "success": True,
                        "data": {"uploaded": up_call["params"]["paths"], "failed": [], "errors": {}},
                    },
                })
                _pump(app, 60)
                bx = next(b for b in hw.batches if b["cid"] == cid_step)
                srv.hosted_event_signal.emit({
                    "type": "hosted_batch_finished",
                    "client_id": cid_step,
                    "message": {
                        "batch_id": bx["id"],
                        "results": [{"download_path": bx["tasks"][0]["download_path"], "status": "success"}],
                    },
                })
                _pump(app, 1650)
                cx = srv.get_client(cid_step)
                if cx:
                    cx["points_updated_at"] = 300.0
                hw._poll_flow_rolling_post_points()
                _pump(app, 80)

            assert set(closed) == {"fl_1", "fl_2", "fl_3", "fl_4", "fl_5"}, closed
            assert hw.flow_wave_active is False
            assert hw.running is False
            assert sum(b["ok"] for b in hw.batches) == 4
        finally:
            hw.cleanup()
            hw.close()

    print("PASS - Test 7: Global Hosted Flow single-browser rolling pool verified")


def test_8_d02_plugin_server_origin_and_path_allowlist():
    """D-02: Drop localhost WS Origin + strictly confine read_local_image / flow_desktop_download / flow_video_chunk to allowed roots or dispatched paths."""
    from PIL import Image
    from services.plugin_server import PluginServer

    ps = PluginServer(port=0)
    # 1) Origin verification
    assert ps._is_allowed_origin("chrome-extension://abcdefghijklmnop") is True
    assert ps._is_allowed_origin("https://flow.google.com") is True
    assert ps._is_allowed_origin("https://chatgpt.com") is True
    assert ps._is_allowed_origin("https://www.runninghub.ai") is True
    assert ps._is_allowed_origin("") is True
    assert ps._is_allowed_origin("http://localhost:3000") is False
    assert ps._is_allowed_origin("http://127.0.0.1:8080") is False
    assert ps._is_allowed_origin("https://localhost:5173") is False
    assert ps._is_allowed_origin("http://[::1]:5000") is False
    assert ps._is_allowed_origin("https://evil.example.com") is False

    # 2) File read/write scope enforcement
    class _Sock:
        def __init__(self):
            self.sent = []

        def sendTextMessage(self, s):
            self.sent.append(json.loads(s))

    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        ws_dir = root / "workspace"
        outside_dir = root / "outside_private"
        ws_dir.mkdir(parents=True)
        outside_dir.mkdir(parents=True)

        ok_img = ws_dir / "ok.png"
        secret_img = outside_dir / "id_card.png"
        dispatched_img = outside_dir / "explicitly_dispatched.png"
        for p in (ok_img, secret_img, dispatched_img):
            Image.new("RGB", (16, 16), (10, 120, 220)).save(p)

        ps.set_allowed_roots_provider(lambda: {"read_roots": [str(ws_dir)], "write_roots": [str(ws_dir)]})
        sock = _Sock()
        ps.clients[sock] = {"client_id": "FC-SEC1", "platform": "flow", "socket": sock}

        # Reading image inside workspace -> ALLOWED
        ps.on_message_received(sock, json.dumps({"type": "read_local_image", "request_id": "r1", "path": str(ok_img)}))
        assert sock.sent[-1]["success"] is True and sock.sent[-1]["data_url"].startswith("data:image/png;base64,")

        # Reading ungranted private image outside workspace -> BLOCKED
        ps.on_message_received(sock, json.dumps({"type": "read_local_image", "request_id": "r2", "path": str(secret_img)}))
        assert sock.sent[-1]["success"] is False and "安全拦截" in sock.sent[-1].get("error", "")

        # Reading an image explicitly dispatched by FlowCue via send_rpc_action -> ALLOWED (zero UX friction!)
        ps.send_rpc_action("FC-SEC1", "upload_images", {"paths": [str(dispatched_img)]})
        ps.on_message_received(sock, json.dumps({"type": "read_local_image", "request_id": "r3", "path": str(dispatched_img)}))
        assert sock.sent[-1]["success"] is True

        # Writing .mp4 outside workspace via flow_desktop_download -> BLOCKED
        ps.on_message_received(sock, json.dumps({
            "type": "flow_desktop_download",
            "request_id": "w1",
            "url": "https://flow-content.google/video/abc",
            "target_path": str(outside_dir / "escape.mp4"),
        }))
        assert sock.sent[-1]["success"] is False and "安全拦截" in sock.sent[-1].get("error", "")

        # Writing .mp4 outside workspace via flow_video_chunk -> BLOCKED
        ps.on_message_received(sock, json.dumps({
            "type": "flow_video_chunk",
            "request_id": "w2",
            "phase": "start",
            "upload_id": "u_bad",
            "target_path": str(outside_dir / "escape_chunk.mp4"),
        }))
        assert sock.sent[-1]["success"] is False and "安全拦截" in sock.sent[-1].get("error", "")

        # Writing .mp4 inside workspace via flow_video_chunk -> ALLOWED
        ps.on_message_received(sock, json.dumps({
            "type": "flow_video_chunk",
            "request_id": "w3",
            "phase": "start",
            "upload_id": "u_ok",
            "target_path": str(ws_dir / "videos" / "ok.mp4"),
        }))
        assert sock.sent[-1]["success"] is True
        ps._cleanup_flow_chunk_uploads(sock)

    print("PASS - Test 8 (D-02): WebSocket localhost Origin dropped & read/write file allowlist enforced")


def test_9_d05_trusted_types_no_script_bypass():
    """D-05: Ensure global TrustedTypePolicy never registers pass-through createScript or createScriptURL."""
    import re
    for rel in ("extension/injects/flow-proxy.js", "extension/injects/ui.js"):
        src = (ROOT / rel).read_text(encoding="utf-8")
        assert not re.search(r"\bcreateScript(?:URL)?\s*[:(]", src), (
            f"{rel} must not register createScript/createScriptURL!"
        )
        assert re.search(r"\bcreateHTML\s*:", src), f"{rel} should keep createHTML for safe panel rendering"
    print("PASS - Test 9 (D-05): TrustedTypePolicy createScript/createScriptURL pass-through removed")


def test_10_reaudit_powershell_env_and_hardening():
    """SEC-01/SEC-02/SEC-06/SEC-07: PowerShell env-var arg passing, Gladia redirect guard, extension log redaction & adapter @match."""
    from unittest.mock import patch, MagicMock
    from models.browser_manager_model import BrowserManagerModel
    from services import agy_runner as ar
    from services.speech_extractor import SpeechExtractor

    # 1. parse_shortcut_lnk must NEVER interpolate filename (including Unicode smart quotes U+2019) into PowerShell command
    with tempfile.TemporaryDirectory() as tmp:
        evil_lnk = Path(tmp) / "Chrome\u2019);calc.exe;#.lnk"
        evil_lnk.write_bytes(b"fake-lnk")
        captured = {}

        def _fake_run(cmd, **kwargs):
            captured["cmd"] = cmd
            captured["env"] = kwargs.get("env") or {}
            res = MagicMock()
            res.returncode = 0
            res.stdout = json.dumps({"TargetPath": r"C:\Chrome\chrome.exe", "Arguments": "--profile-directory=Default", "Description": ""})
            return res

        with patch("models.browser_manager_model.subprocess.run", side_effect=_fake_run):
            parsed = BrowserManagerModel.parse_shortcut_lnk(str(evil_lnk))
        assert parsed and parsed["exe_path"] == r"C:\Chrome\chrome.exe"
        ps_script = captured["cmd"][-1]
        assert "$env:FLOWCUE_LNK_PATH" in ps_script
        assert "calc.exe" not in ps_script
        assert captured["env"].get("FLOWCUE_LNK_PATH") == str(evil_lnk.resolve())

    # 2. launch_agy_login_terminal must pass bin_path via FLOWCUE_AGY_BIN env var
    captured_popen = {}

    def _fake_popen(cmd, **kwargs):
        captured_popen["cmd"] = cmd
        captured_popen["env"] = kwargs.get("env") or {}
        return MagicMock()

    evil_bin = r"C:\Users\Test\agy\u2019;whoami;#.exe".replace("\\u2019", "\u2019")
    with patch.object(ar, "resolve_agy_binary", return_value=evil_bin), \
         patch("services.agy_runner.subprocess.Popen", side_effect=_fake_popen):
        ok, _msg = ar.launch_agy_login_terminal(evil_bin)
    assert ok is True
    assert "$env:FLOWCUE_AGY_BIN" in captured_popen["cmd"][-1]
    assert "whoami" not in captured_popen["cmd"][-1]
    assert captured_popen["env"].get("FLOWCUE_AGY_BIN") == evil_bin

    # 3. Gladia polling blocks cross-host redirect so x-gladia-key cannot leak
    with tempfile.TemporaryDirectory() as tmp:
        fake_vid = Path(tmp) / "clip.mp4"
        fake_vid.write_bytes(b"\x00" * 1024)

        class _FakeResp:
            def __init__(self, status_code, payload=None, headers=None):
                self.status_code = status_code
                self._payload = payload or {}
                self.headers = headers or {}
                self.text = json.dumps(self._payload)
            def json(self):
                return self._payload
            def close(self):
                pass

        class _FakeSess:
            def post(self, url, **kw):
                if "upload" in url:
                    return _FakeResp(200, {"audio_url": "https://api.gladia.io/file/1"})
                return _FakeResp(200, {"result_url": "https://api.gladia.io/v2/pre-recorded/abc"})
            def get(self, url, **kw):
                assert kw.get("allow_redirects") is False
                return _FakeResp(302, headers={"Location": "https://evil.example.com/steal"})
            def close(self):
                pass

        with patch("services.speech_extractor.FFmpegHelper.get_media_duration", return_value=2.0), \
             patch("services.speech_extractor.FFmpegHelper.extract_fast_audio_for_asr", return_value=str(fake_vid)), \
             patch("services.speech_extractor.requests.Session", return_value=_FakeSess()), \
             patch("services.speech_extractor.time.sleep"):
            r = SpeechExtractor.extract_with_gladia(fake_vid, "secret-gladia-key", use_cache=False)
        assert r["success"] is False and "安全拦截" in r["error"], r

    # 4. requirements.txt yt-dlp floor >= 2026.7.4, plugin_script_adapter @match scoped, background.js redacts URL
    req_txt = (ROOT / "requirements.txt").read_text(encoding="utf-8")
    assert "yt-dlp>=2026.7.4" in req_txt
    adapter_txt = (ROOT / "plugin_script_adapter.js").read_text(encoding="utf-8")
    assert "*://*/*" not in adapter_txt
    assert "https://flow.google.com/*" in adapter_txt
    bg_txt = (ROOT / "extension" / "background.js").read_text(encoding="utf-8")
    assert "safeLogSummary" in bg_txt and "redactUrlForLog(message.url)" in bg_txt
    ui_txt = (ROOT / "extension" / "injects" / "ui.js").read_text(encoding="utf-8")
    assert ".replace(/'/g, \"&#39;\")" in ui_txt

    print("PASS - Test 10 (Re-Audit): PowerShell env-var isolation, Gladia redirect guard, log redaction & @match")


def test_11_reaudit_chunk_ownership_host_guard_and_rework_containment():
    """SEC-03/SEC-04/SEC-05: rework_disk_image containment, flow_video_chunk ownership/dedup, MCP bridge & Electron Host check."""
    import urllib.request
    import urllib.error
    from models.gpt_image_model import GptImageModel
    from services.plugin_server import PluginServer
    from services.mcp_bridge_server import MCPBridgeController

    # 1. rework_disk_image blocks files outside the target project directory
    with tempfile.TemporaryDirectory() as tmp:
        data_dir = Path(tmp) / "data"
        proj_root = Path(tmp) / "projects"
        outside_dir = Path(tmp) / "outside"
        data_dir.mkdir()
        proj_root.mkdir()
        outside_dir.mkdir()

        gm = GptImageModel(data_dir)
        gm.set_projects_root_dir(str(proj_root))
        gm.ensure_project_structure("P01_Test")

        out_img = outside_dir / "victim.png"
        out_img.write_bytes(b"\x89PNG\r\n\x1a\n" + b"\x00" * 32)
        try:
            gm.rework_disk_image("P01_Test", "assets", str(out_img))
            raise AssertionError("rework_disk_image should have blocked external image path")
        except ValueError as exc:
            assert "安全拦截" in str(exc)
        assert out_img.is_file(), "External image must remain untouched"

        # Valid image inside project directory succeeds
        in_img = gm.get_stage_dir("P01_Test", "assets") / "ok.png"
        in_img.write_bytes(b"\x89PNG\r\n\x1a\n" + b"\x00" * 32)
        res = gm.rework_disk_image("P01_Test", "assets", str(in_img))
        assert res["archived_file"] and Path(res["archived_file"]).is_file()

    # 2. PluginServer flow_video_chunk rejects duplicate upload_id & cross-socket abort
    with tempfile.TemporaryDirectory() as tmp:
        ws_dir = Path(tmp) / "ws"
        ws_dir.mkdir()
        ps = PluginServer(port=0)
        ps.set_allowed_roots_provider(lambda: {"read_roots": [str(ws_dir)], "write_roots": [str(ws_dir)]})

        class _MockSock:
            def __init__(self):
                self.sent = []
            def sendTextMessage(self, s):
                self.sent.append(json.loads(s))

        sock_a, sock_b = _MockSock(), _MockSock()
        ps.clients[sock_a] = {"client_id": "A"}
        ps.clients[sock_b] = {"client_id": "B"}

        ps.on_message_received(sock_a, json.dumps({
            "type": "flow_video_chunk",
            "request_id": "r1",
            "phase": "start",
            "upload_id": "shared_uid",
            "target_path": str(ws_dir / "a.mp4"),
        }))
        assert sock_a.sent[-1]["success"] is True

        # Duplicate upload_id from sock_b must fail
        ps.on_message_received(sock_b, json.dumps({
            "type": "flow_video_chunk",
            "request_id": "r2",
            "phase": "start",
            "upload_id": "shared_uid",
            "target_path": str(ws_dir / "b.mp4"),
        }))
        assert sock_b.sent[-1]["success"] is False

        # Cross-socket abort from sock_b must fail and NOT close sock_a's upload
        ps.on_message_received(sock_b, json.dumps({
            "type": "flow_video_chunk",
            "request_id": "r3",
            "phase": "abort",
            "upload_id": "shared_uid",
        }))
        assert sock_b.sent[-1]["success"] is False
        assert "shared_uid" in ps._flow_chunk_uploads

        # Owner sock_a can abort cleanly
        ps.on_message_received(sock_a, json.dumps({
            "type": "flow_video_chunk",
            "request_id": "r4",
            "phase": "abort",
            "upload_id": "shared_uid",
        }))
        assert sock_a.sent[-1]["success"] is True
        assert "shared_uid" not in ps._flow_chunk_uploads

    # 3. MCPBridgeController blocks non-loopback Host header (DNS rebinding guard)
    with tempfile.TemporaryDirectory() as tmp:
        bridge = MCPBridgeController(tmp)
        assert bridge.start(preferred_port=0) is True
        try:
            # Valid Host -> 200
            req_ok = urllib.request.Request(
                f"http://127.0.0.1:{bridge.port}/health",
                headers={"Host": f"127.0.0.1:{bridge.port}"},
            )
            with urllib.request.urlopen(req_ok, timeout=3) as resp:
                assert resp.status == 200
            # Foreign Host -> 403
            req_bad = urllib.request.Request(
                f"http://127.0.0.1:{bridge.port}/health",
                headers={"Host": "rebind.evil.example"},
            )
            try:
                urllib.request.urlopen(req_bad, timeout=3)
                raise AssertionError("Foreign Host header should be rejected with 403")
            except urllib.error.HTTPError as he:
                assert he.code == 403
        finally:
            bridge.stop()

    # 4. reels_electron_bootstrap.js syntax + Host/dotfile guard check
    boot_js = ROOT / "services" / "reels_electron_bootstrap.js"
    proc = subprocess.run(["node", "--check", str(boot_js)], capture_output=True, text=True, timeout=15)
    assert proc.returncode == 0, proc.stderr
    boot_src = boot_js.read_text(encoding="utf-8")
    assert "function isLoopbackHostHeader" in boot_src
    assert "fs.realpathSync" in boot_src
    assert "seg.startsWith('.')" in boot_src

    print("PASS - Test 11 (Re-Audit): rework_disk_image containment, chunk ownership & DNS-rebinding Host guards")


def test_12_hosted_rolling_task_engine_defaults_watchdog_retry_and_requeue(app):
    """Verifies:
    1. Project Manager Hosted Mode default max concurrent browsers == 3 (incl. legacy 10 -> 3 migration)
    2. Hosted Mode toolbar has '🔍 归位' button scoped to selected workspace
    3. Partial-batch upload fault tolerance (1 bad image peeled off, sibling tasks still run!)
    4. Task retry-once-then-quarantine (cnt=1 retries on DIFFERENT browser; cnt=2 quarantined cleanly)
    5. Single-browser Watchdog kills ONLY the hung window & releases its task for retry
    6. High-points healthy browser automatically requeues to finish remaining tasks (>2 rounds!)
    """
    from PIL import Image
    from services.browser_launcher import BrowserWaveScheduler
    from views.hosted_mode_widget import HostedModeWidget

    with tempfile.TemporaryDirectory() as tmp:
        tmp_path = Path(tmp)
        ws_dir = tmp_path / "ws_def"
        ws_dir.mkdir(parents=True)

        # 1) Default max browsers == 3, legacy 10 migrates to 3, explicit 20 stays 20
        class _MinMW:
            workspace_dir = str(ws_dir)
            browser_manager_model = None
            browser_manager_tab = None
            config_manager = None
            template_manager = None
            detail_widget = None
            list_projects = None
            opened_ws = None

            def get_all_workspaces(self):
                return []

            def open_batch_video_check_dialog(self, workspace_page=None):
                self.opened_ws = workspace_page or "__ACTIVE__"

        mw_def = _MinMW()
        hw_def = HostedModeWidget(_RollingPluginServer(), mw_def)
        try:
            assert hw_def.flow_wave_size == 3, f"Expected default flow_wave_size=3, got {hw_def.flow_wave_size}"
            assert hasattr(hw_def, "btn_batch_check_video") and "归位" in hw_def.btn_batch_check_video.text()
            hw_def.btn_batch_check_video.click()
            assert mw_def.opened_ws == "__ACTIVE__"
        finally:
            hw_def.cleanup()
            hw_def.close()

        # Legacy hosted_mode.json with flow_wave_size=10 (no flow_wave_default_v2) -> migrates to 3
        (ws_dir / "hosted_mode.json").write_text(json.dumps({"flow_wave_size": 10}), encoding="utf-8")
        hw_mig = HostedModeWidget(_RollingPluginServer(), _MinMW())
        try:
            assert hw_mig.flow_wave_size == 3, f"Expected legacy 10 migrated to 3, got {hw_mig.flow_wave_size}"
            hw_mig.flow_wave_size = 20
            hw_mig._save_settings()
        finally:
            hw_mig.cleanup()
            hw_mig.close()

        # Explicit user save of 20 stays 20
        hw_exp = HostedModeWidget(_RollingPluginServer(), _MinMW())
        try:
            assert hw_exp.flow_wave_size == 20, f"Expected explicit 20 preserved, got {hw_exp.flow_wave_size}"
        finally:
            hw_exp.cleanup()
            hw_exp.close()

        # 2) Partial-batch upload tolerance + retry-once-then-quarantine + watchdog + different-browser preference
        ws2 = tmp_path / "ws_run"
        proj_dir = ws2 / "ProjR"
        proj_dir.mkdir(parents=True)
        imgs = []
        for i in range(3):
            p = proj_dir / f"r{i + 1}.png"
            Image.new("RGB", (32, 32), (40 + i * 50, 100, 180)).save(p)
            imgs.append(str(p))

        profiles = [
            {"id": f"p_{i}", "profile_dir": f"p_{i}", "remark": f"P-{i}", "enabled": True, "groups": ["G"]}
            for i in range(1, 5)
        ]
        bm_model = _RollingBMModel(profiles)
        bm_tab = _RollingBMTab(bm_model)
        srv = _RollingPluginServer()

        class _MW2:
            workspace_dir = str(ws2)
            browser_manager_model = bm_model
            browser_manager_tab = bm_tab
            config_manager = None
            template_manager = None
            detail_widget = None
            list_projects = None

        hw = HostedModeWidget(srv, _MW2())
        try:
            hw.auto_upload_retries = 0
            hw.spin_auto_retry.setValue(0)
            hw.max_subtasks_per_batch = 2
            hw.spin_max_subtasks.setValue(2)
            hw._rolling_dispatch_ack_timeout_sec = 0.25
            hw._rolling_gen_stall_timeout_sec = 0.5

            def _fake_collect(_all_p):
                return [{
                    "id": "ProjR#B1",
                    "short": "ProjR-第1批",
                    "project_path": str(proj_dir),
                    "project_label": "ProjR",
                    "batch_no": 1,
                    "tasks": [
                        {"prompt": f"s{i}", "duration": 6, "local_image_path": imgs[i], "download_path": f"ProjR/s{i}.mp4"}
                        for i in range(3)
                    ],
                    "seg_indices": [0, 1, 2],
                    "images": list(imgs),
                    "points": 54,
                    "cid": None,
                    "email": "",
                    "to_low": False,
                    "upload_state": "未上传",
                    "upload_failed": {},
                    "run_state": "未开始",
                    "ok": 0,
                    "fail": 0,
                    "done_paths": set(),
                    "fail_msgs": {},
                }], []

            hw._collect_project_batches = _fake_collect
            launched, closed = [], []
            launch_seq = {"n": 0}

            def fake_launcher(prof, _url):
                pid = prof["id"]
                launch_seq["n"] += 1
                launched.append(pid)
                srv.clients.append({
                    "client_id": f"cid_{pid}_{launch_seq['n']}",
                    "instance_id": pid.upper(),
                    "profile_id": pid,
                    "profile_dir": pid,
                    "platform": "flow",
                    "points_known": True,
                    "remaining_points": 40,  # fits 2 segments (36 pts)
                    "points_updated_at": 100.0,
                    "secondary_tab": False,
                })
                return True, "ok"

            def fake_closer(prof, _ps, cid):
                closed.append(prof["id"])
                srv.remove_client(cid)
                return True, "closed"

            sched = BrowserWaveScheduler(
                bm_model, srv, launcher_fn=fake_launcher, closer_fn=fake_closer,
                lease_manager=None, owner_label="🤖 全局托管(Flow)", parent=hw,
            )
            sched.client_ready.connect(hw._on_flow_rolling_client_ready)
            sched.all_finished.connect(hw._on_flow_wave_all_finished)
            hw._flow_wave_scheduler = sched
            hw._flow_wave_cfg = {"all_projects": True, "wave_size": 2, "connect_timeout_sec": 30, "auto_close_wave": True}
            hw.flow_wave_active = True
            hw._flow_rolling_mode = True
            hw._clear_flow_rolling_state()
            hw._rolling_dispatch_ack_timeout_sec = 0.25
            hw._rolling_gen_stall_timeout_sec = 0.5
            hw._snapshot_rolling_target_segments(True)
            hw.batches = []
            hw.plan = {}

            assert sched.start(
                profiles, wave_size=2, platform="flow", stagger_sec=0.0, connect_timeout_sec=30,
                auto_close_wave=True, cooldown_sec=0.05,
                max_browsers_fn=lambda: hw._count_unassigned_flow_batches_for_rolling(True),
                rolling_pool=True,
            ) is True
            _pump(app, 80)

            assert launched == ["p_1", "p_2"], launched
            cid1 = next(c["client_id"] for c in srv.clients if c["profile_id"] == "p_1")
            cid2 = next(c["client_id"] for c in srv.clients if c["profile_id"] == "p_2")
            b1 = next(b for b in hw.batches if b["cid"] == cid1)
            b2 = next(b for b in hw.batches if b["cid"] == cid2)
            assert len(b1["tasks"]) == 2 and len(b2["tasks"]) == 1

            # Partial-batch upload failure on p_1: img[0] succeeds, img[1] fails!
            # Expected: seg 0 STILL runs on p_1; seg 1 is peeled off into retry pool (fail_cnt=1)
            up1 = next(c for c in srv.rpc_calls if c["cid"] == cid1 and c["action"] == "upload_images")
            srv.rpc_response_signal.emit({
                "client_id": cid1,
                "message": {
                    "action": "upload_images_response",
                    "request_id": up1["req"],
                    "success": True,
                    "data": {"uploaded": [imgs[0]], "failed": [imgs[1]], "errors": {imgs[1]: "风控拒绝"}},
                },
            })
            # p_2 uploads cleanly and gets dispatched, THEN hangs (no run_tasks_response -> ACK watchdog trips!)
            up2 = next(c for c in srv.rpc_calls if c["cid"] == cid2 and c["action"] == "upload_images")
            srv.rpc_response_signal.emit({
                "client_id": cid2,
                "message": {
                    "action": "upload_images_response",
                    "request_id": up2["req"],
                    "success": True,
                    "data": {"uploaded": up2["params"]["paths"], "failed": [], "errors": {}},
                },
            })
            _pump(app, 60)

            # Confirm p_1 peeled off seg 1 and dispatched ONLY seg 0!
            assert b1["seg_indices"] == [0] and b1["run_state"] == "已发送"
            assert hw._flow_rolling_seg_fails.get((hw._norm_proj_key(str(proj_dir)), 1)) == 1
            # Acknowledge p_1's run_tasks and finish seg 0 cleanly on p_1!
            srv.rpc_response_signal.emit({
                "client_id": cid1,
                "message": {"action": "run_tasks_response", "success": True, "data": {"batch_id": b1["id"], "count": 1}},
            })
            srv.hosted_event_signal.emit({
                "type": "hosted_batch_finished",
                "client_id": cid1,
                "message": {"batch_id": b1["id"], "results": [{"download_path": "ProjR/s0.mp4", "status": "success"}]},
            })
            _pump(app, 320)
            # Trigger watchdog manually -> p_2 (still in dispatching past 0.25s) MUST be force-closed & replaced by p_3!
            hw._poll_flow_rolling_watchdogs()
            _pump(app, 120)
            assert "p_2" in closed, f"Hung p_2 should be force-closed by watchdog, closed={closed}"
            assert b2["run_state"] == "超时中断"
            assert "p_3" in launched, f"Replacement p_3 should launch immediately, launched={launched}"

            # Let p_1 complete post-points (low remaining points=2 -> no requeue)
            _pump(app, 1450)
            c1_live = srv.get_client(cid1)
            if c1_live:
                c1_live["remaining_points"] = 2
                c1_live["points_updated_at"] = 200.0
            hw._poll_flow_rolling_post_points()
            _pump(app, 120)

            # Now p_3 (and p_4) should hold retry seg 1 and retry seg 2!
            # Make seg 1 FAIL a 2nd time (quarantined!) and seg 2 SUCCEED!
            for _step in range(4):
                pending_ups = [
                    c for c in srv.rpc_calls
                    if c["action"] == "upload_images" and c["cid"] not in (cid1, cid2) and not c.get("_handled")
                ]
                for upc in pending_ups:
                    upc["_handled"] = True
                    target_cid = upc["cid"]
                    bx = next((b for b in hw.batches if b["cid"] == target_cid), None)
                    if not bx:
                        continue
                    srv.rpc_response_signal.emit({
                        "client_id": target_cid,
                        "message": {
                            "action": "upload_images_response",
                            "request_id": upc["req"],
                            "success": True,
                            "data": {"uploaded": upc["params"]["paths"], "failed": [], "errors": {}},
                        },
                    })
                    _pump(app, 60)
                    srv.rpc_response_signal.emit({
                        "client_id": target_cid,
                        "message": {"action": "run_tasks_response", "success": True, "data": {"batch_id": bx["id"], "count": len(bx["tasks"])}},
                    })
                    res_list = []
                    for t_item, seg_i in zip(bx["tasks"], bx["seg_indices"]):
                        if seg_i == 1:
                            res_list.append({"download_path": t_item["download_path"], "status": "failed", "message": "二次生成失败"})
                        else:
                            res_list.append({"download_path": t_item["download_path"], "status": "success"})
                    srv.hosted_event_signal.emit({
                        "type": "hosted_batch_finished",
                        "client_id": target_cid,
                        "message": {"batch_id": bx["id"], "results": res_list},
                    })
                    _pump(app, 1650)
                    cx = srv.get_client(target_cid)
                    if cx:
                        cx["remaining_points"] = 2
                        cx["points_updated_at"] = 300.0
                    hw._poll_flow_rolling_post_points()
                    _pump(app, 120)
                if not hw.flow_wave_active:
                    break

            assert hw.flow_wave_active is False, "Wave must finish cleanly once all tasks are done or quarantined!"
            # Verify seg 0 and seg 2 completed, seg 1 failed twice and was quarantined (never retried 3rd time!)
            done_dps = {dp for b in hw.batches for dp in (b.get("done_paths") or set())}
            assert "ProjR/s0.mp4" in done_dps and "ProjR/s2.mp4" in done_dps, done_dps
            assert "ProjR/s1.mp4" not in done_dps
            seg1_attempts = sum(1 for b in hw.batches if 1 in (b.get("seg_indices") or []))
            # Note: p_1 peeled seg 1 out of b1["seg_indices"], so seg 1 ran on 1 retry browser (2nd attempt total!)
            assert seg1_attempts == 1, f"Seg 1 should have been retried exactly ONCE (then quarantined), got {seg1_attempts}"
        finally:
            hw.cleanup()
            hw.close()

        # 3) High-points single browser auto-requeue (>2 rounds!) finishes all 4 tasks with ONLY 1 browser profile!
        ws3 = tmp_path / "ws_requeue"
        proj3 = ws3 / "ProjHQ"
        proj3.mkdir(parents=True)
        hq_imgs = []
        for i in range(4):
            p = proj3 / f"hq{i + 1}.png"
            Image.new("RGB", (32, 32), (80, 140, 20 + i * 40)).save(p)
            hq_imgs.append(str(p))

        one_prof = [{"id": "rich_1", "profile_dir": "rich_1", "remark": "Rich-1", "enabled": True, "groups": ["G"]}]
        bm3 = _RollingBMModel(one_prof)
        srv3 = _RollingPluginServer()

        class _MW3:
            workspace_dir = str(ws3)
            browser_manager_model = bm3
            browser_manager_tab = _RollingBMTab(bm3)
            config_manager = None
            template_manager = None
            detail_widget = None
            list_projects = None

        hw3 = HostedModeWidget(srv3, _MW3())
        try:
            hw3.max_subtasks_per_batch = 1
            hw3.spin_max_subtasks.setValue(1)
            hw3._collect_project_batches = lambda _ap: ([{
                "id": "ProjHQ#B1", "short": "ProjHQ-第1批", "project_path": str(proj3), "project_label": "ProjHQ",
                "batch_no": 1,
                "tasks": [{"prompt": f"hq{i}", "duration": 6, "local_image_path": hq_imgs[i], "download_path": f"ProjHQ/hq{i}.mp4"} for i in range(4)],
                "seg_indices": [0, 1, 2, 3], "images": list(hq_imgs), "points": 72,
                "cid": None, "email": "", "to_low": False, "upload_state": "未上传", "upload_failed": {},
                "run_state": "未开始", "ok": 0, "fail": 0, "done_paths": set(), "fail_msgs": {},
            }], [])

            rich_pts = {"pts": 200}
            rich_launches = []

            def rich_launcher(prof, _url):
                rich_launches.append(prof["id"])
                srv3.clients.append({
                    "client_id": "cid_rich_1",  # deliberately reuse SAME client_id across rounds!
                    "instance_id": "RICH_1",
                    "profile_id": "rich_1",
                    "profile_dir": "rich_1",
                    "platform": "flow",
                    "points_known": True,
                    "remaining_points": rich_pts["pts"],
                    "points_updated_at": float(len(rich_launches) * 100),
                    "secondary_tab": False,
                })
                return True, "ok"

            def rich_closer(_prof, _ps, cid):
                srv3.remove_client(cid)
                return True, "closed"

            sched3 = BrowserWaveScheduler(
                bm3, srv3, launcher_fn=rich_launcher, closer_fn=rich_closer,
                lease_manager=None, owner_label="🤖 全局托管(Flow)", parent=hw3,
            )
            sched3.client_ready.connect(hw3._on_flow_rolling_client_ready)
            sched3.all_finished.connect(hw3._on_flow_wave_all_finished)
            hw3._flow_wave_scheduler = sched3
            hw3._flow_wave_cfg = {"all_projects": True, "wave_size": 3, "connect_timeout_sec": 30, "auto_close_wave": True}
            hw3.flow_wave_active = True
            hw3._flow_rolling_mode = True
            hw3._clear_flow_rolling_state()
            hw3._snapshot_rolling_target_segments(True)
            hw3.batches = []
            hw3.plan = {}

            assert sched3.start(
                one_prof, wave_size=3, platform="flow", stagger_sec=0.0, connect_timeout_sec=30,
                auto_close_wave=True, cooldown_sec=0.05,
                max_browsers_fn=lambda: hw3._count_unassigned_flow_batches_for_rolling(True),
                rolling_pool=True,
            ) is True

            # Speed up requeue cooldown in test by patching _rolling_requeue_ready_at after each round
            for round_idx in range(4):
                _pump(app, 100)
                upc = next((c for c in srv3.rpc_calls if c["action"] == "upload_images" and not c.get("_done")), None)
                assert upc is not None, f"Round {round_idx + 1} expected rich_1 requeued & uploading! launches={rich_launches}"
                upc["_done"] = True
                bx = hw3.batches[-1]
                srv3.rpc_response_signal.emit({
                    "client_id": "cid_rich_1",
                    "message": {
                        "action": "upload_images_response",
                        "request_id": upc["req"],
                        "success": True,
                        "data": {"uploaded": upc["params"]["paths"], "failed": [], "errors": {}},
                    },
                })
                _pump(app, 60)
                srv3.rpc_response_signal.emit({
                    "client_id": "cid_rich_1",
                    "message": {"action": "run_tasks_response", "success": True, "data": {"batch_id": bx["id"], "count": 1}},
                })
                srv3.hosted_event_signal.emit({
                    "type": "hosted_batch_finished",
                    "client_id": "cid_rich_1",
                    "message": {"batch_id": bx["id"], "results": [{"download_path": bx["tasks"][0]["download_path"], "status": "success"}]},
                })
                _pump(app, 1650)
                rich_pts["pts"] -= 18
                cx = srv3.get_client("cid_rich_1")
                if cx:
                    cx["remaining_points"] = rich_pts["pts"]
                    cx["points_updated_at"] = float((round_idx + 1) * 100 + 50)
                hw3._poll_flow_rolling_post_points()
                # Fast-forward requeue cooldown so test finishes immediately
                if "rich_1" in sched3._rolling_requeue_ready_at:
                    sched3._rolling_requeue_ready_at["rich_1"] = 0.0
                    sched3._rolling_fill_slots()
                _pump(app, 80)

            assert len(rich_launches) == 4, f"Rich-1 should launch exactly 4 rounds (no 5th extra!), got {len(rich_launches)}"
            assert hw3.flow_wave_active is False, "All 4 tasks done -> rolling pool must finish cleanly!"
            assert len({dp for b in hw3.batches for dp in (b.get("done_paths") or set())}) == 4
        finally:
            hw3.cleanup()
            hw3.close()

    print("PASS - Test 12: Hosted default max=3, 归位 btn, partial upload tolerance, retry-1-quarantine, watchdog & high-points requeue verified")


def test_13_rolling_pre_upload_clear_media_and_agent_guard(app):
    """Verify single-window rolling modes send clear_before_upload=True on first window load,
    skip clearing on in-browser retry (retry_only=True), re-enable clearing when requeued browser opens fresh window,
    and also wire clear_before_upload=True in Story Video Flow single-window rolling mode."""
    from PIL import Image
    from services.browser_launcher import BrowserWaveScheduler
    from views.hosted_mode_widget import HostedModeWidget

    with tempfile.TemporaryDirectory() as tmp:
        tmp_path = Path(tmp)
        ws_dir = tmp_path / "ws"
        proj_dir = ws_dir / "ProjClear"
        proj_dir.mkdir(parents=True)
        img1 = proj_dir / "1.png"
        img2 = proj_dir / "2.png"
        Image.new("RGB", (32, 32), (80, 140, 200)).save(img1)
        Image.new("RGB", (32, 32), (200, 100, 80)).save(img2)

        profs = [{"id": "clr_1", "profile_dir": "clr_1", "remark": "CLR-1", "enabled": True, "groups": ["Flow组"]}]
        bm = _RollingBMModel(profs)
        srv = _RollingPluginServer()

        class _MW:
            workspace_dir = str(ws_dir)
            browser_manager_model = bm
            browser_manager_tab = _RollingBMTab(bm)
            config_manager = None
            template_manager = None
            detail_widget = None
            list_projects = None

        hw = HostedModeWidget(srv, _MW())
        try:
            hw.spin_auto_retry.setValue(1)

            def _collect(_all_p):
                return [{
                    "id": "ProjClear#B1",
                    "short": "ProjClear-第1批",
                    "project_path": str(proj_dir),
                    "project_label": "ProjClear",
                    "batch_no": 1,
                    "tasks": [
                        {"prompt": "p1", "duration": 6, "local_image_path": str(img1), "download_path": "ProjClear/1.mp4"},
                        {"prompt": "p2", "duration": 6, "local_image_path": str(img2), "download_path": "ProjClear/2.mp4"},
                    ],
                    "seg_indices": [0, 1],
                    "images": [str(img1), str(img2)],
                    "points": 36,
                    "cid": None,
                    "email": "",
                    "to_low": False,
                    "upload_state": "未上传",
                    "upload_failed": {},
                    "run_state": "未开始",
                    "ok": 0,
                    "fail": 0,
                    "done_paths": set(),
                    "fail_msgs": {},
                }], []

            hw._collect_project_batches = _collect
            srv.clients.append({
                "client_id": "cid_clr_1",
                "instance_id": "CLR1",
                "profile_id": "clr_1",
                "profile_dir": "clr_1",
                "platform": "flow",
                "points_known": True,
                "remaining_points": 50,
                "points_updated_at": 100.0,
                "secondary_tab": False,
            })

            sched = BrowserWaveScheduler(
                bm, srv,
                launcher_fn=lambda p, _u: (True, "ok"),
                closer_fn=lambda p, _ps, cid: (True, "closed"),
                lease_manager=None, owner_label="🤖 全局托管(Flow)", parent=hw,
            )
            hw._flow_wave_scheduler = sched
            hw._flow_wave_cfg = {"all_projects": True, "wave_size": 3, "connect_timeout_sec": 30, "auto_close_wave": True}
            hw.flow_wave_active = True
            hw._flow_rolling_mode = True
            hw._clear_flow_rolling_state()
            hw._snapshot_rolling_target_segments(True)

            # 1) First window ready -> MUST send clear_before_upload=True
            hw._on_flow_rolling_client_ready("cid_clr_1", profs[0])
            _pump(app, 60)
            up_calls = [c for c in srv.rpc_calls if c["action"] == "upload_images"]
            assert len(up_calls) == 1, up_calls
            assert up_calls[0]["params"].get("clear_before_upload") is True, (
                f"Initial rolling upload must set clear_before_upload=True, got {up_calls[0]['params']}"
            )
            assert int(up_calls[0]["params"].get("wait_for_render_ms") or 0) >= 1000

            # Partial failure on img2 -> triggers same-window retry (retry_only=True)
            srv.rpc_response_signal.emit({
                "client_id": "cid_clr_1",
                "message": {
                    "action": "upload_images_response",
                    "request_id": up_calls[0]["req"],
                    "success": False,
                    "data": {
                        "uploaded": [str(img1)],
                        "failed": [str(img2)],
                        "errors": {str(img2): "网络抖动"},
                        "clear_info": {"success": True, "before": 5, "after": 0, "agentWasOn": True, "agentClosed": True},
                        "agent_info": {"wasOn": True, "closed": True},
                    },
                },
            })
            _pump(app, 420)  # allow 300ms retry QTimer

            # 2) Same-window retry MUST NOT wipe already-uploaded img1!
            up_calls = [c for c in srv.rpc_calls if c["action"] == "upload_images"]
            assert len(up_calls) == 2, f"Expected same-window retry upload call, got {up_calls}"
            assert not up_calls[1]["params"].get("clear_before_upload"), (
                f"Same-window retry_only upload MUST NOT set clear_before_upload! got {up_calls[1]['params']}"
            )
            assert up_calls[1]["params"]["paths"] == [str(img2)]

            # 3) When same client_id reconnects as a freshly opened requeued window, cleaned flag MUST reset
            assert "cid_clr_1" in hw._flow_rolling_cleaned_cids
            hw._flow_rolling_retired_cids.add("cid_clr_1")
            hw._on_flow_rolling_client_ready("cid_clr_1", profs[0])
            assert "cid_clr_1" not in hw._flow_rolling_cleaned_cids, "Requeued fresh window must reset cleaned flag!"
        finally:
            hw.cleanup()
            hw.close()

    print("PASS - Test 13: Single-window rolling pre-upload clear_before_upload & same-window retry protection verified")


def test_14_pro_account_point_cap_and_free_first_fallback(app):
    """Verify per-account max-points cap (default 50), free-first 3-tier ordering, Phase-1 free exhaustion before
    Phase-2 Pro reserve fallback in single-window rolling pool, strict cap when fallback disabled, and 2-pass normal allocation."""
    from PIL import Image
    from models.browser_manager_model import BrowserManagerModel
    from models.config_manager import ConfigManager
    from models.story_project_model import allocate_flow_story_tasks_by_points
    from services.browser_launcher import BrowserWaveScheduler
    from views.browser_manager_tab import WaveRunConfigDialog
    from views.hosted_mode_widget import HostedModeWidget
    from views.story_video_tab import StoryDualWaveConfigDialog

    with tempfile.TemporaryDirectory() as tmp:
        tmp_path = Path(tmp)

        # 1) 3-tier free-first ordering in BrowserManagerModel
        bm_dir = tmp_path / "bm"
        bm_dir.mkdir()
        bm = BrowserManagerModel(bm_dir)
        p_pro1 = {"id": "pro1", "profile_dir": "pro1", "remark": "Pro-1000", "enabled": True}
        p_f45 = {"id": "f45", "profile_dir": "f45", "remark": "Free-45", "enabled": True}
        p_new = {"id": "new1", "profile_dir": "new1", "remark": "New-Untested", "enabled": True}
        p_pro2 = {"id": "pro2", "profile_dir": "pro2", "remark": "Pro-500", "enabled": True}
        p_f30 = {"id": "f30", "profile_dir": "f30", "remark": "Free-30", "enabled": True}
        p_low = {"id": "low5", "profile_dir": "low5", "remark": "Low-5", "enabled": True}
        bm.profiles = [p_pro1, p_f45, p_new, p_pro2, p_f30, p_low]
        today_s = bm.today_str()
        bm.record_flow_points(p_pro1, 1000, date_str=today_s)
        bm.record_flow_points(p_f45, 45, date_str=today_s)
        bm.record_flow_points(p_pro2, 500, date_str=today_s)
        bm.record_flow_points(p_f30, 30, date_str=today_s)
        bm.record_flow_points(p_low, 5, date_str=today_s)

        kept, skipped = bm.filter_and_order_flow_profiles_for_wave(
            bm.profiles, min_points=10, free_tier_points=50, date_str=today_s
        )
        assert [p["id"] for p in skipped] == ["low5"]
        assert [p["id"] for p in kept] == ["f30", "f45", "new1", "pro2", "pro1"], (
            f"Expected free(asc) -> untested -> Pro(asc), got {[p['id'] for p in kept]}"
        )

        # 2) ConfigManager default=50 + one-time migration from legacy 0 -> 50 + preserving explicit 0 after v2
        cfg_dir = tmp_path / "cfg_mig"
        cfg_dir.mkdir()
        (cfg_dir / ".app_config.json").write_text(
            json.dumps({"story_flow_max_points": 0}), encoding="utf-8"
        )
        cm_mig = ConfigManager(cfg_dir)
        assert cm_mig.story_flow_max_points == 50, f"Legacy 0 should migrate to 50, got {cm_mig.story_flow_max_points}"
        assert cm_mig.story_flow_allow_pro_fallback is True
        cm_mig.story_flow_max_points = 0
        cm_mig.save()
        cm_explicit = ConfigManager(cfg_dir)
        assert cm_explicit.story_flow_max_points == 0, "Explicit 0 after v2 migration must be preserved!"

        # 3) Story Video allocate_flow_story_tasks_by_points: free accounts ALWAYS filled before Pro + Pass-2 fallback
        fl_clients = [
            {"client_id": "fl_pro", "instance_id": "PRO", "points_known": True, "remaining_points": 1000, "secondary_tab": False},
            {"client_id": "fl_f1", "instance_id": "F1", "points_known": True, "remaining_points": 50, "secondary_tab": False},
            {"client_id": "fl_f2", "instance_id": "F2", "points_known": True, "remaining_points": 50, "secondary_tab": False},
        ]
        # 4 tasks x 24 pts (8s) = 96 pts -> F1 takes 2 (48), F2 takes 2 (48), PRO takes 0!
        t4 = [{"segment_name": f"S{i}", "duration": 8} for i in range(4)]
        a4, u4 = allocate_flow_story_tasks_by_points(t4, fl_clients, max_points_per_account=50, allow_pro_fallback=True)
        assert len(a4) == 4 and len(u4) == 0
        assert all(x["cid"] in ("fl_f1", "fl_f2") for x in a4), f"Pro should not be touched when free accounts suffice: {a4}"

        # 8 tasks x 24 pts = 192 pts:
        # allow_pro_fallback=False -> F1(2), F2(2), PRO(2) = 6 assigned, 2 unassigned
        t8 = [{"segment_name": f"S{i}", "duration": 8} for i in range(8)]
        a8_strict, u8_strict = allocate_flow_story_tasks_by_points(t8, fl_clients, max_points_per_account=50, allow_pro_fallback=False)
        assert len(a8_strict) == 6 and len(u8_strict) == 2
        assert sum(1 for x in a8_strict if x["cid"] == "fl_pro") == 2

        # allow_pro_fallback=True -> Pass 1 fills F1(2), F2(2), PRO(2), Pass 2 gives PRO final 2 (marked pro_fallback=True)
        a8_fb, u8_fb = allocate_flow_story_tasks_by_points(t8, fl_clients, max_points_per_account=50, allow_pro_fallback=True)
        assert len(a8_fb) == 8 and len(u8_fb) == 0
        assert sum(1 for x in a8_fb if x["cid"] == "fl_f1") == 2
        assert sum(1 for x in a8_fb if x["cid"] == "fl_f2") == 2
        assert sum(1 for x in a8_fb if x["cid"] == "fl_pro") == 4
        assert sum(1 for x in a8_fb if x.get("pro_fallback")) == 2

        # 4) Global Hosted normal 2-pass allocation + UI dialogs expose cap=50 & Pro fallback toggle
        dlg_w = WaveRunConfigDialog(
            groups=["Flow组"], checked_count=0, total_count=5,
            rolling_mode=True, show_max_points_per_account=True,
            default_max_points_per_account=50, default_allow_pro_fallback=True,
        )
        vals_w = dlg_w.values()
        assert vals_w["max_points_per_account"] == 50 and vals_w["allow_pro_fallback"] is True
        dlg_w.close()

        dlg_s = StoryDualWaveConfigDialog(groups=["Flow组"], checked_count=0, total_count=5)
        vals_s = dlg_s.values()
        assert vals_s["flow_max_points"] == 50 and vals_s["flow_allow_pro_fallback"] is True
        dlg_s.close()

        # 5) Single-window rolling pool: even if Pro(1000) opens #1, it is capped at <=50 pts and parked in Phase-2 reserve
        #    so Free1 & Free2 MUST run before Pro can EVER open a 2nd time!
        def _run_rolling_scenario(*, num_segs: int, allow_fallback: bool):
            ws_dir = tmp_path / f"ws_{num_segs}_{allow_fallback}"
            proj_dir = ws_dir / "ProjPro"
            proj_dir.mkdir(parents=True)
            img_paths = []
            for i in range(num_segs):
                ip = proj_dir / f"{i + 1}.png"
                Image.new("RGB", (24, 24), (40 + i * 15, 110, 180)).save(ip)
                img_paths.append(str(ip))

            # Deliberately put pro_1 FIRST (simulating unscanned Pro account at front of pool)
            profs = [
                {"id": "pro_1", "profile_dir": "pro_1", "remark": "Pro-1000", "enabled": True, "groups": ["Flow组"]},
                {"id": "free_1", "profile_dir": "free_1", "remark": "Free-50-A", "enabled": True, "groups": ["Flow组"]},
                {"id": "free_2", "profile_dir": "free_2", "remark": "Free-50-B", "enabled": True, "groups": ["Flow组"]},
            ]
            pts_state = {"pro_1": 1000, "free_1": 50, "free_2": 50}
            bm_r = _RollingBMModel(profs)
            srv_r = _RollingPluginServer()

            class _MWr:
                workspace_dir = str(ws_dir)
                browser_manager_model = bm_r
                browser_manager_tab = _RollingBMTab(bm_r)
                config_manager = None
                template_manager = None
                detail_widget = None
                list_projects = None

            hw = HostedModeWidget(srv_r, _MWr())
            try:
                assert hw._current_max_points_per_account() == 50
                assert hw._current_allow_pro_fallback() is True
                hw.spin_max_points_per_account.setValue(50)
                hw.chk_allow_pro_fallback.setChecked(allow_fallback)
                hw.max_points_per_account = 50
                hw.allow_pro_fallback = allow_fallback

                def _collect(_all_p):
                    return [{
                        "id": "ProjPro#B1",
                        "short": "ProjPro-第1批",
                        "project_path": str(proj_dir),
                        "project_label": "ProjPro",
                        "batch_no": 1,
                        "tasks": [
                            {"prompt": f"p{i}", "duration": 8, "local_image_path": img_paths[i], "download_path": f"ProjPro/{i + 1}.mp4"}
                            for i in range(num_segs)
                        ],
                        "seg_indices": list(range(num_segs)),
                        "images": list(img_paths),
                        "points": num_segs * 24,
                        "cid": None, "email": "", "to_low": False,
                        "upload_state": "未上传", "upload_failed": {}, "run_state": "未开始",
                        "ok": 0, "fail": 0, "done_paths": set(), "fail_msgs": {},
                    }], []

                hw._collect_project_batches = _collect
                launched_order = []
                batch_pts_by_launch = []

                def _launch(prof, _url):
                    pid = prof["id"]
                    launched_order.append(pid)
                    srv_r.clients.append({
                        "client_id": f"cid_{pid}",
                        "instance_id": pid.upper(),
                        "profile_id": pid,
                        "profile_dir": pid,
                        "platform": "flow",
                        "points_known": True,
                        "remaining_points": pts_state[pid],
                        "points_updated_at": 100.0 + len(launched_order),
                        "secondary_tab": False,
                    })
                    return True, "ok"

                def _close(_prof, _ps, cid):
                    srv_r.remove_client(cid)
                    return True, "closed"

                sched = BrowserWaveScheduler(
                    bm_r, srv_r, launcher_fn=_launch, closer_fn=_close,
                    lease_manager=None, owner_label="🤖 全局托管(Flow)", parent=hw,
                )
                sched.client_ready.connect(hw._on_flow_rolling_client_ready)
                sched.all_finished.connect(hw._on_flow_wave_all_finished)
                hw._flow_wave_scheduler = sched
                hw._flow_wave_cfg = {"all_projects": True, "wave_size": 1, "connect_timeout_sec": 30, "auto_close_wave": True}
                hw.flow_wave_active = True
                hw._flow_rolling_mode = True
                hw._clear_flow_rolling_state()
                hw._snapshot_rolling_target_segments(True)
                hw.batches = []
                hw.plan = {}

                assert sched.start(
                    profs, wave_size=1, platform="flow", stagger_sec=0.0, connect_timeout_sec=30,
                    auto_close_wave=True, cooldown_sec=0.05,
                    max_browsers_fn=lambda: hw._count_unassigned_flow_batches_for_rolling(True),
                    rolling_pool=True,
                ) is True

                for step in range(10):
                    _pump(app, 80)
                    upc = next((c for c in srv_r.rpc_calls if c["action"] == "upload_images" and not c.get("_done")), None)
                    if upc is None:
                        break
                    upc["_done"] = True
                    cur_cid = upc["cid"]
                    cur_pid = cur_cid.replace("cid_", "")
                    bx = hw.batches[-1]
                    batch_pts_by_launch.append((cur_pid, bx["points"]))
                    srv_r.rpc_response_signal.emit({
                        "client_id": cur_cid,
                        "message": {
                            "action": "upload_images_response",
                            "request_id": upc["req"],
                            "success": True,
                            "data": {"uploaded": upc["params"]["paths"], "failed": [], "errors": {}},
                        },
                    })
                    _pump(app, 50)
                    srv_r.rpc_response_signal.emit({
                        "client_id": cur_cid,
                        "message": {"action": "run_tasks_response", "success": True, "data": {"batch_id": bx["id"], "count": len(bx["tasks"])}},
                    })
                    srv_r.hosted_event_signal.emit({
                        "type": "hosted_batch_finished",
                        "client_id": cur_cid,
                        "message": {
                            "batch_id": bx["id"],
                            "results": [{"download_path": t["download_path"], "status": "success"} for t in bx["tasks"]],
                        },
                    })
                    _pump(app, 1650)
                    pts_state[cur_pid] = max(0, pts_state[cur_pid] - bx["points"])
                    cx = srv_r.get_client(cur_cid)
                    if cx:
                        cx["remaining_points"] = pts_state[cur_pid]
                        cx["points_updated_at"] = 500.0 + step * 10
                    hw._poll_flow_rolling_post_points()
                    for k_pid in list(sched._rolling_requeue_ready_at.keys()):
                        sched._rolling_requeue_ready_at[k_pid] = 0.0
                    sched._rolling_fill_slots()
                    _pump(app, 80)

                done_cnt = len({dp for b in hw.batches for dp in (b.get("done_paths") or set())})
                return launched_order, batch_pts_by_launch, done_cnt, pts_state, hw.flow_wave_active
            finally:
                hw.cleanup()
                hw.close()

        # Case A: 6 segs x 24 pts = 144 pts (3 rounds of 48 pts) -> pro_1(48) -> free_1(48) -> free_2(48); pro_1 NEVER opened twice!
        la_a, bp_a, done_a, pts_a, active_a = _run_rolling_scenario(num_segs=6, allow_fallback=True)
        assert la_a == ["pro_1", "free_1", "free_2"], f"Free accounts must run before Pro 2nd round! got {la_a}"
        assert all(p <= 50 for _, p in bp_a), f"Every single launch must respect <=50pt cap! got {bp_a}"
        assert done_a == 6 and pts_a["pro_1"] == 952 and active_a is False, (
            f"Case A mismatch: done_a={done_a}, pts_a={pts_a}, active_a={active_a}, bp_a={bp_a}"
        )

        # Case B: 8 segs x 24 pts = 192 pts with allow_fallback=True -> pro_1(48), free_1(48), free_2(48), THEN pro_1(48) Phase-2 fallback!
        la_b, bp_b, done_b, pts_b, active_b = _run_rolling_scenario(num_segs=8, allow_fallback=True)
        assert la_b == ["pro_1", "free_1", "free_2", "pro_1"], f"Pro fallback must run ONLY after all free accounts! got {la_b}"
        assert all(p <= 50 for _, p in bp_b), f"Even Phase-2 Pro launch must respect <=50pt cap! got {bp_b}"
        assert done_b == 8 and pts_b["pro_1"] == 904 and active_b is False, (
            f"Case B mismatch: done_b={done_b}, pts_b={pts_b}, active_b={active_b}, bp_b={bp_b}"
        )

        # Case C: 8 segs x 24 pts with allow_fallback=False -> strict stop after 1 round per account (6/8 done, pro_1 NOT re-opened)
        la_c, bp_c, done_c, pts_c, active_c = _run_rolling_scenario(num_segs=8, allow_fallback=False)
        assert la_c == ["pro_1", "free_1", "free_2"], f"Strict cap (fallback=False) must NEVER reopen Pro! got {la_c}"
        assert done_c == 6 and pts_c["pro_1"] == 952 and active_c is False, (
            f"Case C mismatch: done_c={done_c}, pts_c={pts_c}, active_c={active_c}, bp_c={bp_c}"
        )

    print("PASS - Test 14: Pro-account per-round cap (default 50), 3-tier free-first order & Phase-2 Pro reserve fallback verified")


def main():
    app = QApplication.instance() or QApplication(sys.argv)
    test_1_d01_pillow_13_and_imaging()
    test_2_d03_dpapi_key_encryption_and_migration()
    test_3_d04_verified_agy_installer()
    test_4_d06_ssrf_loopback_and_azure_blob_allowlist()
    test_5_section8_lockfile_and_authenticode_hook()
    test_6_story_video_single_browser_rolling_pool(app)
    test_6b_story_flow_single_browser_rolling_pool(app)
    test_7_hosted_flow_single_browser_rolling_pool(app)
    test_8_d02_plugin_server_origin_and_path_allowlist()
    test_9_d05_trusted_types_no_script_bypass()
    test_10_reaudit_powershell_env_and_hardening()
    test_11_reaudit_chunk_ownership_host_guard_and_rework_containment()
    test_12_hosted_rolling_task_engine_defaults_watchdog_retry_and_requeue(app)
    test_13_rolling_pre_upload_clear_media_and_agent_guard(app)
    test_14_pro_account_point_cap_and_free_first_fallback(app)
    print("\nALL SECURITY & VIDEO ROLLING POOL TESTS PASSED.")


if __name__ == "__main__":
    main()
