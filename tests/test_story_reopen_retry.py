import os
import sys
import tempfile
import time
from pathlib import Path
from unittest.mock import MagicMock

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from PIL import Image
from PyQt6.QtCore import QObject, pyqtSignal
from PyQt6.QtWidgets import QApplication

from models.browser_manager_model import BrowserManagerModel
from models.config_manager import ConfigManager
from models.story_project_model import (
    STORY_PLATFORM_DOLA,
    STORY_PLATFORM_FLOW,
    STORY_PLATFORM_PIXVERSE,
    STORY_PLATFORM_RUNNINGHUB,
    set_story_segment_engine,
)
from services.plugin_server import PluginServer
from services.browser_launcher import BrowserProfileLeaseManager, BrowserWaveScheduler
from views.story_video_tab import StoryVideoTabWidget


class _FakePluginServer(QObject):
    client_connected_signal = pyqtSignal(dict)
    client_updated_signal = pyqtSignal(dict)
    client_disconnected_signal = pyqtSignal(str)
    rpc_response_signal = pyqtSignal(dict)
    hosted_event_signal = pyqtSignal(dict)

    def __init__(self):
        super().__init__()
        self.clients: list[dict] = []
        self.rpc_calls: list[dict] = []
        self._running = True

    def is_running(self):
        return self._running

    def get_online_clients(self, platform: str | None = None):
        if not platform:
            return list(self.clients)
        p_norm = str(platform).strip().lower()
        return [c for c in self.clients if str(c.get("platform") or "").strip().lower() == p_norm]

    def get_client(self, cid: str):
        for c in self.clients:
            if c.get("client_id") == cid:
                return c
        return None

    def send_rpc_action(self, cid: str, action: str, params: dict):
        if not self.get_client(cid):
            return ""
        req_id = f"req_{len(self.rpc_calls) + 1}"
        self.rpc_calls.append({"req": req_id, "cid": cid, "action": action, "params": dict(params or {})})
        return req_id

    def query_all_clients_points(self, platform: str | None = None, params: dict | None = None):
        return 0

    def close_client_browser(self, cid: str, token: str):
        return True

    def remove_client(self, cid: str, *, emit_signal: bool = True):
        before = len(self.clients)
        self.clients = [c for c in self.clients if c.get("client_id") != cid]
        if emit_signal and len(self.clients) != before:
            self.client_disconnected_signal.emit(cid)


class _FakeBMTab:
    def __init__(self, model: BrowserManagerModel):
        self.model = model
        self._checked_ids = set()

    def get_profiles_for_wave(self, group_name="__ALL__", only_checked=False):
        return list(self.model.profiles)

    def schedule_refresh(self):
        pass


def _pump(app: QApplication, ms: int = 20):
    deadline = time.monotonic() + ms / 1000.0
    while True:
        app.processEvents()
        if time.monotonic() >= deadline:
            break
        time.sleep(0.004)


def _create_dummy_images(seg_dir: Path, count: int = 1):
    for i in range(1, count + 1):
        Image.new("RGB", (32, 32), (40 * i % 255, 100, 180)).save(seg_dir / f"k{i}.png")


def _submit_all_waiting_rh(tab: StoryVideoTabWidget, srv: _FakePluginServer, app: QApplication):
    for _ in range(30):
        tab._dispatch_next_rh_task()
        sent = [t for t in tab.rh_tasks if t.get("status") == "已发送" and t.get("batch_id")]
        if not sent:
            break
        for t in sent:
            srv.hosted_event_signal.emit({
                "type": "hosted_task_status",
                "client_id": t["cid"],
                "message": {"batch_id": t["batch_id"], "platform": "runninghub", "status": "submitted"},
            })
        _pump(app, 20)


def _complete_rh_task(t: dict, srv: _FakePluginServer, app: QApplication):
    Path(t["target_video_path"]).parent.mkdir(parents=True, exist_ok=True)
    Path(t["target_video_path"]).write_bytes(b"\x00" * 20480)
    srv.hosted_event_signal.emit({
        "type": "hosted_task_status",
        "client_id": t["cid"],
        "message": {"batch_id": t["batch_id"], "platform": "runninghub", "status": "success", "message": "done"},
    })
    _pump(app, 30)


def test_1_manual_mode_10_browsers_2_fail_close_reopen_retry_once_then_skip(app: QApplication):
    """Manual mode: 10 browsers run 10 RH tasks, 2 fail -> ONLY those 2 close & reopen same browsers -> retry 1x -> 1 succeeds, 1 still fails -> skipped."""
    with tempfile.TemporaryDirectory() as tmp:
        tmp_path = Path(tmp)
        ws_dir = tmp_path / "ws"
        ws_dir.mkdir(parents=True)
        story_root = tmp_path / "stories"
        cm = ConfigManager(ws_dir)
        cm.story_root_dir = str(story_root)
        cm.save()

        proj_dir = story_root / "01_十窗两败重开测试"
        seg_names = [f"EP01_SC01_SEG{i:02d}_10s_镜头{i}" for i in range(1, 11)]
        for sn in seg_names:
            sd = proj_dir / sn
            sd.mkdir(parents=True)
            _create_dummy_images(sd, 2)
            (sd / "prompt.txt").write_text(f"测试提示词 {sn} @image1", encoding="utf-8")

        bm = BrowserManagerModel(ws_dir)
        bm.defaults["launch_stagger_sec"] = 0.0
        profs = []
        srv = _FakePluginServer()
        launch_gen: dict[str, int] = {}
        for i in range(1, 11):
            p = bm.add_profile({
                "browser_kind": "brave",
                "exe_path": r"C:\Fake\brave.exe",
                "user_data_dir": r"C:\Fake\RH_UD",
                "profile_dir": f"RH_{i}",
                "instance_id": f"FC-RH{i:02d}",
                "group": "RH组",
            })
            profs.append(p)
            launch_gen[p["id"]] = 1
            srv.clients.append({
                "client_id": f"cid_RH_{i}_v1",
                "instance_id": p["instance_id"],
                "instance_name": f"RH_{i}",
                "launch_profile_id": p["id"],
                "platform": "runninghub",
                "secondary_tab": False,
                "logged_in": True,
                "free_quota_available": True,
            })

        closed_log: list[tuple[str, str]] = []
        launched_log: list[str] = []

        def fake_close(prof, ps, cid):
            closed_log.append((prof["profile_dir"], cid))
            ps.remove_client(cid, emit_signal=True)
            return True, "closed"

        def fake_launch(prof, _url):
            pdir = prof["profile_dir"]
            pid = prof["id"]
            launched_log.append(pdir)
            launch_gen[pid] = launch_gen.get(pid, 1) + 1
            new_cid = f"cid_{pdir}_v{launch_gen[pid]}"
            srv.clients.append({
                "client_id": new_cid,
                "instance_id": prof["instance_id"],
                "instance_name": pdir,
                "launch_profile_id": pid,
                "platform": "runninghub",
                "secondary_tab": False,
                "logged_in": True,
                "free_quota_available": True,
            })
            return True, "launched"

        mw = MagicMock()
        mw.browser_manager_model = bm
        mw.browser_manager_tab = _FakeBMTab(bm)

        tab = StoryVideoTabWidget(srv, cm, mw)
        tab._reopen_cooldown_sec = 0.03
        tab._story_reopen_close_fn = fake_close
        tab._story_reopen_launch_fn = fake_launch
        try:
            tab.reload_story_projects()
            tab._set_all_checked(True)
            _pump(app)

            cnt = tab.on_rh_allocate(all_checked=True, silent=True)
            assert cnt == 10, f"Expected 10 allocated tasks, got {cnt}"
            tab.on_rh_start_run(silent=True)
            _submit_all_waiting_rh(tab, srv, app)

            assert len(tab.rh_tasks) == 10
            assert all(t["status"] == "生成中" for t in tab.rh_tasks)

            # Verify desktop explicitly sets max_attempts=1 (no in-page resend!)
            rh_run_calls = [c for c in srv.rpc_calls if c["action"] == "run_tasks"]
            assert len(rh_run_calls) == 10
            assert all(c["params"]["tasks"][0].get("max_attempts") == 1 for c in rh_run_calls), rh_run_calls[0]

            t2 = next(t for t in tab.rh_tasks if t["cid"] == "cid_RH_2_v1")
            t7 = next(t for t in tab.rh_tasks if t["cid"] == "cid_RH_7_v1")
            other_tasks = [t for t in tab.rh_tasks if t not in (t2, t7)]

            # Fail ONLY RH_2 and RH_7 simultaneously!
            srv.hosted_event_signal.emit({
                "type": "hosted_task_status",
                "client_id": "cid_RH_2_v1",
                "message": {"batch_id": t2["batch_id"], "platform": "runninghub", "status": "failed", "message": "页面执行失败"},
            })
            srv.hosted_event_signal.emit({
                "type": "hosted_task_status",
                "client_id": "cid_RH_7_v1",
                "message": {"batch_id": t7["batch_id"], "platform": "runninghub", "status": "failed", "message": "云端渲染异常"},
            })

            # Wait for ONLY RH_2 and RH_7 to close, cool down, reopen with v2 client_ids, and re-bind
            for _ in range(80):
                _pump(app, 20)
                if t2.get("cid") == "cid_RH_2_v2" and t7.get("cid") == "cid_RH_7_v2":
                    break

            assert {p for p, _ in closed_log} == {"RH_2", "RH_7"}, f"Only RH_2 & RH_7 may close: {closed_log}"
            assert set(launched_log) == {"RH_2", "RH_7"}, f"Only RH_2 & RH_7 may reopen: {launched_log}"
            assert t2["cid"] == "cid_RH_2_v2", f"t2 must reopen on RH_2 v2, got {t2['cid']}"
            assert t7["cid"] == "cid_RH_7_v2", f"t7 must reopen on RH_7 v2, got {t7['cid']}"
            assert all(ot["status"] == "生成中" for ot in other_tasks), "Other 8 browsers must remain untouched!"

            # Submit both retried tasks -> verify new batch_id (__r2) and max_attempts=1
            _submit_all_waiting_rh(tab, srv, app)
            assert t2["status"] == "生成中" and "__r2" in t2["batch_id"]
            assert t7["status"] == "生成中" and "__r2" in t7["batch_id"]

            # RH_2 retry SUCCEEDS; RH_7 retry FAILS AGAIN -> must skip RH_7 without reopening a 2nd time!
            _complete_rh_task(t2, srv, app)
            assert t2["status"] == "完成"

            srv.hosted_event_signal.emit({
                "type": "hosted_task_status",
                "client_id": "cid_RH_7_v2",
                "message": {"batch_id": t7["batch_id"], "platform": "runninghub", "status": "failed", "message": "重试仍执行失败"},
            })
            _pump(app, 100)
            assert t7["status"] == "已跳过(重试失败)", f"Expected skipped status, got {t7['status']}"
            assert t7["task_id"] in tab._story_quarantined_task_ids
            assert launched_log.count("RH_7") == 1, f"RH_7 must only reopen ONCE, got {launched_log}"
            assert tab.rh_running is True, "Must wait for the other 8 healthy browsers to finish!"

            # Complete all 8 healthy browsers -> run finishes cleanly!
            for ot in other_tasks:
                _complete_rh_task(ot, srv, app)
            _pump(app, 50)
            assert tab.rh_running is False
            assert sum(1 for t in tab.rh_tasks if t["status"] == "完成") == 9
            assert sum(1 for t in tab.rh_tasks if t["status"] == "已跳过(重试失败)") == 1
        finally:
            tab.cleanup()
            tab.close()
    print("PASS - Test 1: Manual mode 10 browsers, 2 fail -> close & reopen ONLY those 2 -> retry 1x -> 1 ok, 1 skipped")


def test_2_rolling_mode_zero_spares_same_browser_reopen(app: QApplication):
    """Single-window rolling mode with ZERO spare browsers: failed browser closes & reopens ITSELF, retries once, succeeds."""
    with tempfile.TemporaryDirectory() as tmp:
        tmp_path = Path(tmp)
        ws_dir = tmp_path / "ws"
        ws_dir.mkdir(parents=True)
        story_root = tmp_path / "stories"
        cm = ConfigManager(ws_dir)
        cm.story_root_dir = str(story_root)
        cm.save()

        proj_dir = story_root / "01_零备用号重开测试"
        for i in (1, 2):
            sd = proj_dir / f"EP01_SC01_SEG0{i}_10s_片段{i}"
            sd.mkdir(parents=True)
            _create_dummy_images(sd, 1)
            (sd / "prompt.txt").write_text(f"提示词 {i} @image1", encoding="utf-8")

        bm = BrowserManagerModel(ws_dir)
        bm.defaults["launch_stagger_sec"] = 0.0
        profs = [
            bm.add_profile({
                "browser_kind": "brave",
                "exe_path": r"C:\Fake\brave.exe",
                "user_data_dir": r"C:\Fake\RH_UD",
                "profile_dir": f"RH_{i}",
                "instance_id": f"FC-ZR{i}",
                "group": "RH组",
            })
            for i in (1, 2)
        ]

        srv = _FakePluginServer()
        launched: list[str] = []
        closed: list[str] = []
        gen_seq: dict[str, int] = {}

        def fake_launch(p, _url):
            pdir = p["profile_dir"]
            launched.append(pdir)
            gen_seq[pdir] = gen_seq.get(pdir, 0) + 1
            srv.clients.append({
                "client_id": f"cid_{pdir}_v{gen_seq[pdir]}",
                "instance_id": p["instance_id"],
                "instance_name": pdir,
                "launch_profile_id": p["id"],
                "platform": "runninghub",
                "secondary_tab": False,
                "logged_in": True,
                "free_quota_available": True,
            })
            return True, "ok"

        def fake_close(p, ps, cid):
            closed.append(p["profile_dir"])
            ps.remove_client(cid, emit_signal=True)
            return True, "closed"

        mw = MagicMock()
        mw.browser_manager_model = bm
        mw.browser_manager_tab = _FakeBMTab(bm)

        tab = StoryVideoTabWidget(srv, cm, mw)
        tab._reopen_cooldown_sec = 0.03
        try:
            tab.reload_story_projects()
            tab._set_all_checked(True)
            _pump(app)

            leases = BrowserProfileLeaseManager()
            sched = BrowserWaveScheduler(
                bm, srv, launcher_fn=fake_launch, closer_fn=fake_close, lease_manager=leases, owner_label="🎬 故事视频(RH)"
            )
            sched.all_finished.connect(lambda ok, s: tab._on_platform_wave_all_finished(STORY_PLATFORM_RUNNINGHUB, ok, s))
            tab._rh_wave_scheduler = sched
            tab._rh_wave_cfg = {"all_projects": True, "rh_wave_size": 2, "connect_timeout_sec": 10, "auto_close_wave": True}
            tab.rh_wave_active = True
            assert tab._start_single_story_wave_platform(STORY_PLATFORM_RUNNINGHUB, profs, sched) is True
            _pump(app, 60)

            assert launched == ["RH_1", "RH_2"], launched
            _submit_all_waiting_rh(tab, srv, app)
            t1 = next(t for t in tab.rh_tasks if t["cid"] == "cid_RH_1_v1")
            t2 = next(t for t in tab.rh_tasks if t["cid"] == "cid_RH_2_v1")

            # RH_2 fails when spare pool is completely EMPTY -> must close & reopen RH_2 ITSELF!
            srv.hosted_event_signal.emit({
                "type": "hosted_task_status",
                "client_id": "cid_RH_2_v1",
                "message": {"batch_id": t2["batch_id"], "platform": "runninghub", "status": "failed", "message": "页面异常"},
            })
            for _ in range(60):
                _pump(app, 20)
                if t2.get("cid") == "cid_RH_2_v2":
                    break

            assert closed == ["RH_2"], f"Only RH_2 should close: {closed}"
            assert launched == ["RH_1", "RH_2", "RH_2"], f"RH_2 must reopen itself: {launched}"
            assert t1["status"] == "生成中", "RH_1 must remain untouched!"
            assert t2["cid"] == "cid_RH_2_v2"

            # Retry on RH_2_v2 succeeds + RH_1 succeeds -> both close cleanly & wave finishes!
            _submit_all_waiting_rh(tab, srv, app)
            _complete_rh_task(t2, srv, app)
            _complete_rh_task(t1, srv, app)
            _pump(app, 80)
            assert tab.rh_wave_active is False
            assert tab.rh_running is False
            assert closed.count("RH_1") == 1 and closed.count("RH_2") == 2, closed
            assert leases.get_all_leases() == {}, f"All leases must be released: {leases.get_all_leases()}"
        finally:
            tab.cleanup()
            tab.close()
    print("PASS - Test 2: Rolling mode with 0 spare profiles reopens failed browser itself and finishes cleanly")


def test_3_rolling_mode_second_fail_skips_and_advances_to_next_segment(app: QApplication):
    """Rolling mode: SEG02 fails 2nd time on reopened RH_2 -> skips SEG02, retires RH_2, launches RH_3 for SEG03."""
    with tempfile.TemporaryDirectory() as tmp:
        tmp_path = Path(tmp)
        ws_dir = tmp_path / "ws"
        ws_dir.mkdir(parents=True)
        story_root = tmp_path / "stories"
        cm = ConfigManager(ws_dir)
        cm.story_root_dir = str(story_root)
        cm.save()

        proj_dir = story_root / "01_二败跳过推进测试"
        for i in (1, 2, 3):
            sd = proj_dir / f"EP01_SC01_SEG0{i}_10s_片段{i}"
            sd.mkdir(parents=True)
            _create_dummy_images(sd, 1)
            (sd / "prompt.txt").write_text(f"提示词 {i} @image1", encoding="utf-8")

        bm = BrowserManagerModel(ws_dir)
        bm.defaults["launch_stagger_sec"] = 0.0
        profs = [
            bm.add_profile({
                "browser_kind": "brave",
                "exe_path": r"C:\Fake\brave.exe",
                "user_data_dir": r"C:\Fake\RH_UD",
                "profile_dir": f"RH_{i}",
                "instance_id": f"FC-SK{i}",
                "group": "RH组",
            })
            for i in (1, 2, 3)
        ]

        srv = _FakePluginServer()
        launched, closed = [], []
        gen_seq: dict[str, int] = {}

        def fake_launch(p, _url):
            pdir = p["profile_dir"]
            launched.append(pdir)
            gen_seq[pdir] = gen_seq.get(pdir, 0) + 1
            srv.clients.append({
                "client_id": f"cid_{pdir}_v{gen_seq[pdir]}",
                "instance_id": p["instance_id"],
                "instance_name": pdir,
                "launch_profile_id": p["id"],
                "platform": "runninghub",
                "secondary_tab": False,
                "logged_in": True,
                "free_quota_available": True,
            })
            return True, "ok"

        def fake_close(p, ps, cid):
            closed.append(p["profile_dir"])
            ps.remove_client(cid, emit_signal=True)
            return True, "closed"

        mw = MagicMock()
        mw.browser_manager_model = bm
        mw.browser_manager_tab = _FakeBMTab(bm)

        tab = StoryVideoTabWidget(srv, cm, mw)
        tab._reopen_cooldown_sec = 0.03
        try:
            tab.reload_story_projects()
            tab._set_all_checked(True)
            _pump(app)

            sched = BrowserWaveScheduler(
                bm, srv, launcher_fn=fake_launch, closer_fn=fake_close, lease_manager=None, owner_label="🎬 故事视频(RH)"
            )
            sched.all_finished.connect(lambda ok, s: tab._on_platform_wave_all_finished(STORY_PLATFORM_RUNNINGHUB, ok, s))
            tab._rh_wave_scheduler = sched
            tab._rh_wave_cfg = {"all_projects": True, "rh_wave_size": 2, "connect_timeout_sec": 10, "auto_close_wave": True}
            tab.rh_wave_active = True
            assert tab._start_single_story_wave_platform(STORY_PLATFORM_RUNNINGHUB, profs, sched) is True
            _pump(app, 60)

            _submit_all_waiting_rh(tab, srv, app)
            t1 = next(t for t in tab.rh_tasks if t["cid"] == "cid_RH_1_v1")
            t2 = next(t for t in tab.rh_tasks if t["cid"] == "cid_RH_2_v1")

            # Fail #1 on RH_2 -> reopens RH_2 (RH_3 must NOT be launched yet!)
            srv.hosted_event_signal.emit({
                "type": "hosted_task_status",
                "client_id": "cid_RH_2_v1",
                "message": {"batch_id": t2["batch_id"], "platform": "runninghub", "status": "failed", "message": "失败1"},
            })
            for _ in range(60):
                _pump(app, 20)
                if t2.get("cid") == "cid_RH_2_v2":
                    break
            assert launched == ["RH_1", "RH_2", "RH_2"], f"RH_3 should NOT launch while RH_2 reopens: {launched}"

            # Submit retry on RH_2_v2, then FAIL #2 -> skipped & RH_3 immediately launches for SEG03!
            _submit_all_waiting_rh(tab, srv, app)
            srv.hosted_event_signal.emit({
                "type": "hosted_task_status",
                "client_id": "cid_RH_2_v2",
                "message": {"batch_id": t2["batch_id"], "platform": "runninghub", "status": "failed", "message": "失败2"},
            })
            for _ in range(60):
                _pump(app, 20)
                if "RH_3" in launched and any(x.get("cid") == "cid_RH_3_v1" for x in tab.rh_tasks):
                    break

            assert t2["status"] == "已跳过(重试失败)", t2["status"]
            assert t2["task_id"] in tab._story_quarantined_task_ids
            assert "RH_3" in launched, f"RH_3 must launch after RH_2 retired: {launched}"
            t3 = next(t for t in tab.rh_tasks if t.get("cid") == "cid_RH_3_v1")
            assert t3["segment_name"].endswith("片段3")

            _submit_all_waiting_rh(tab, srv, app)
            _complete_rh_task(t1, srv, app)
            _complete_rh_task(t3, srv, app)
            _pump(app, 80)
            assert tab._count_pending_segments_for_platform(STORY_PLATFORM_RUNNINGHUB) == 0
            assert tab.rh_wave_active is False
            assert tab.rh_running is False
        finally:
            tab.cleanup()
            tab.close()
    print("PASS - Test 3: Rolling mode 2nd fail skips task, retires slot, and advances to next segment")


def test_4_flow_sibling_protection_deferred_reopen_and_clear_before_upload(app: QApplication):
    """Flow browser with 2 tasks: task 0 fails while task 1 is still running -> protects task 1, then closes & reopens FL_1 with clear_before_upload=True & max_submit_attempts=1."""
    with tempfile.TemporaryDirectory() as tmp:
        tmp_path = Path(tmp)
        ws_dir = tmp_path / "ws"
        ws_dir.mkdir(parents=True)
        story_root = tmp_path / "stories"
        cm = ConfigManager(ws_dir)
        cm.story_root_dir = str(story_root)
        cm.story_flow_max_points = 50
        cm.save()

        proj_dir = story_root / "01_Flow同窗保护重开测试"
        for sn in ("EP01_SC01_SEG01_6s_口播A", "EP01_SC01_SEG02_6s_口播B"):
            sd = proj_dir / sn
            sd.mkdir(parents=True)
            _create_dummy_images(sd, 1)
            (sd / "prompt.txt").write_text(f"Flow 口播 {sn}", encoding="utf-8")
            set_story_segment_engine(proj_dir, sn, STORY_PLATFORM_FLOW, duration=6, mode="VIDEO_FRAMES")

        bm = BrowserManagerModel(ws_dir)
        bm.defaults["launch_stagger_sec"] = 0.0
        p1 = bm.add_profile({
            "browser_kind": "brave",
            "exe_path": r"C:\Fake\brave.exe",
            "user_data_dir": r"C:\Fake\FL_UD",
            "profile_dir": "FL_1",
            "instance_id": "FC-FL01",
            "group": "Flow组",
        })

        srv = _FakePluginServer()
        srv.clients.append({
            "client_id": "cid_FL_1_v1",
            "instance_id": p1["instance_id"],
            "instance_name": "FL_1",
            "launch_profile_id": p1["id"],
            "platform": "flow",
            "secondary_tab": False,
            "points_known": True,
            "remaining_points": 50,
            "points_updated_at": 100.0,
        })

        closed, launched = [], []

        def fake_close(prof, ps, cid):
            closed.append((prof["profile_dir"], cid))
            ps.remove_client(cid, emit_signal=True)
            return True, "closed"

        def fake_launch(prof, _url):
            launched.append(prof["profile_dir"])
            srv.clients.append({
                "client_id": "cid_FL_1_v2",
                "instance_id": prof["instance_id"],
                "instance_name": prof["profile_dir"],
                "launch_profile_id": prof["id"],
                "platform": "flow",
                "secondary_tab": False,
                "points_known": True,
                "remaining_points": 50,
                "points_updated_at": 200.0,
            })
            return True, "ok"

        mw = MagicMock()
        mw.browser_manager_model = bm
        mw.browser_manager_tab = _FakeBMTab(bm)

        tab = StoryVideoTabWidget(srv, cm, mw)
        tab._reopen_cooldown_sec = 0.03
        tab._story_reopen_close_fn = fake_close
        tab._story_reopen_launch_fn = fake_launch
        try:
            tab.reload_story_projects()
            tab._set_all_checked(True)
            _pump(app)

            assert tab.on_rh_allocate(all_checked=True, silent=True) == 2
            tab.on_rh_start_run(silent=True)
            _pump(app, 30)

            up1 = next(c for c in srv.rpc_calls if c["cid"] == "cid_FL_1_v1" and c["action"] == "upload_images")
            srv.rpc_response_signal.emit({
                "client_id": "cid_FL_1_v1",
                "message": {"action": "upload_images_response", "success": True, "data": {"upload_id": up1["params"]["upload_id"]}},
            })
            _pump(app, 30)

            run1 = next(c for c in srv.rpc_calls if c["cid"] == "cid_FL_1_v1" and c["action"] == "run_tasks")
            assert all(x.get("max_submit_attempts") == 1 for x in run1["params"]["tasks"])
            batch1 = run1["params"]["batch_id"]
            srv.rpc_response_signal.emit({
                "client_id": "cid_FL_1_v1",
                "message": {"action": "run_tasks_response", "success": True, "data": {"batch_id": batch1}},
            })
            _pump(app, 20)

            t0, t1 = tab.rh_tasks[0], tab.rh_tasks[1]
            assert t0["status"] == "生成中" and t1["status"] == "生成中"

            # Fail t0 while sibling t1 is STILL generating -> FL_1 MUST NOT close yet!
            srv.hosted_event_signal.emit({
                "type": "hosted_task_status",
                "client_id": "cid_FL_1_v1",
                "message": {"batch_id": batch1, "task_id": t0["task_id"], "status": "failed", "message": "Flow 生成异常"},
            })
            _pump(app, 60)
            assert closed == [], f"FL_1 must stay open while sibling t1 is running: {closed}"
            assert t0["status"] == "等待关窗重开..."
            assert t1["status"] == "生成中"

            # Now sibling t1 succeeds -> immediately triggers closing FL_1, reopening FL_1 v2, and retrying t0 with clear_before_upload=True!
            Path(t1["target_video_path"]).parent.mkdir(parents=True, exist_ok=True)
            Path(t1["target_video_path"]).write_bytes(b"\x00" * 20480)
            srv.hosted_event_signal.emit({
                "type": "hosted_task_status",
                "client_id": "cid_FL_1_v1",
                "message": {"batch_id": batch1, "task_id": t1["task_id"], "status": "success"},
            })

            up2 = None
            for _ in range(80):
                _pump(app, 20)
                up2 = next((c for c in srv.rpc_calls if c["cid"] == "cid_FL_1_v2" and c["action"] == "upload_images"), None)
                if up2 is not None:
                    break

            assert closed == [("FL_1", "cid_FL_1_v1")], closed
            assert launched == ["FL_1"], launched
            assert up2 is not None and up2["params"].get("clear_before_upload") is True, up2

            srv.rpc_response_signal.emit({
                "client_id": "cid_FL_1_v2",
                "message": {"action": "upload_images_response", "success": True, "data": {"upload_id": up2["params"]["upload_id"]}},
            })
            _pump(app, 30)
            run2 = next(c for c in srv.rpc_calls if c["cid"] == "cid_FL_1_v2" and c["action"] == "run_tasks")
            assert len(run2["params"]["tasks"]) == 1 and run2["params"]["tasks"][0].get("max_submit_attempts") == 1
            batch2 = run2["params"]["batch_id"]
            Path(t0["target_video_path"]).parent.mkdir(parents=True, exist_ok=True)
            Path(t0["target_video_path"]).write_bytes(b"\x00" * 20480)
            srv.hosted_event_signal.emit({
                "type": "hosted_task_status",
                "client_id": "cid_FL_1_v2",
                "message": {"batch_id": batch2, "task_id": t0["task_id"], "status": "success"},
            })
            _pump(app, 60)
            assert t0["status"] == "完成" and t1["status"] == "完成"
            assert tab.rh_running is False
        finally:
            tab.cleanup()
            tab.close()
    print("PASS - Test 4: Flow sibling protection -> deferred close & reopen with clear_before_upload & max_submit_attempts=1")


def test_5_reopen_connect_timeout_skips_cleanly_without_hanging(app: QApplication):
    """If a reopened browser fails to launch or never reconnects, task is marked 已跳过(重开超时) and run finishes cleanly."""
    with tempfile.TemporaryDirectory() as tmp:
        tmp_path = Path(tmp)
        ws_dir = tmp_path / "ws"
        ws_dir.mkdir(parents=True)
        story_root = tmp_path / "stories"
        cm = ConfigManager(ws_dir)
        cm.story_root_dir = str(story_root)
        cm.save()

        proj_dir = story_root / "01_重开超时跳过测试"
        sd = proj_dir / "EP01_SC01_SEG01_10s_片段1"
        sd.mkdir(parents=True)
        _create_dummy_images(sd, 1)
        (sd / "prompt.txt").write_text("超时测试 @image1", encoding="utf-8")

        bm = BrowserManagerModel(ws_dir)
        bm.defaults["launch_stagger_sec"] = 0.0
        p1 = bm.add_profile({
            "browser_kind": "brave",
            "exe_path": r"C:\Fake\brave.exe",
            "user_data_dir": r"C:\Fake\RH_UD",
            "profile_dir": "RH_1",
            "instance_id": "FC-TO1",
            "group": "RH组",
        })

        srv = _FakePluginServer()
        srv.clients.append({
            "client_id": "cid_RH_1_v1",
            "instance_id": p1["instance_id"],
            "instance_name": "RH_1",
            "launch_profile_id": p1["id"],
            "platform": "runninghub",
            "secondary_tab": False,
            "logged_in": True,
            "free_quota_available": True,
        })

        def fake_close(_prof, ps, cid):
            ps.remove_client(cid, emit_signal=True)
            return True, "closed"

        def fake_launch_fail(_prof, _url):
            return False, "mock launch failed"

        mw = MagicMock()
        mw.browser_manager_model = bm
        mw.browser_manager_tab = _FakeBMTab(bm)

        tab = StoryVideoTabWidget(srv, cm, mw)
        tab._reopen_cooldown_sec = 0.02
        tab._story_reopen_close_fn = fake_close
        tab._story_reopen_launch_fn = fake_launch_fail
        try:
            tab.reload_story_projects()
            tab._set_all_checked(True)
            _pump(app)

            assert tab.on_rh_allocate(all_checked=True, silent=True) == 1
            tab.on_rh_start_run(silent=True)
            _submit_all_waiting_rh(tab, srv, app)
            t1 = tab.rh_tasks[0]

            srv.hosted_event_signal.emit({
                "type": "hosted_task_status",
                "client_id": "cid_RH_1_v1",
                "message": {"batch_id": t1["batch_id"], "platform": "runninghub", "status": "failed", "message": "页面异常"},
            })
            for _ in range(50):
                _pump(app, 20)
                if not tab.rh_running:
                    break
            assert t1["status"] == "已跳过(重开超时)", t1["status"]
            assert t1["task_id"] in tab._story_quarantined_task_ids
            assert tab.rh_running is False
        finally:
            tab.cleanup()
            tab.close()
    print("PASS - Test 5: Reopen failure/timeout cleanly marks 已跳过(重开超时) without hanging")


def test_6_dola_submit_lock_does_not_block_pixverse_dispatch_and_flow_filter_excludes_px_dola(app: QApplication):
    """Dola uploading/submitting must NEVER block PixVerse from receiving run_tasks; Flow filter must exclude pixverse/dola."""
    with tempfile.TemporaryDirectory() as tmp:
        tmp_path = Path(tmp)
        ws_dir = tmp_path / "ws"
        ws_dir.mkdir(parents=True)
        story_root = tmp_path / "stories"
        cm = ConfigManager(ws_dir)
        cm.story_root_dir = str(story_root)
        cm.save()

        proj_dir = story_root / "01_双平台独立派单测试"
        dola_sd = proj_dir / "EP01_SC01_SEG01_10s_Dola镜头"
        px_sd = proj_dir / "EP01_SC02_SEG02_4s_PixVerse镜头"
        for sd, eng, prompt in (
            (dola_sd, STORY_PLATFORM_DOLA, "Dola测试提示词"),
            (px_sd, STORY_PLATFORM_PIXVERSE, "PixVerse测试提示词"),
        ):
            sd.mkdir(parents=True)
            _create_dummy_images(sd, 1)
            (sd / "prompt.txt").write_text(prompt, encoding="utf-8")
            set_story_segment_engine(proj_dir, sd.name, eng)

        bm = BrowserManagerModel(ws_dir)
        p_dl = bm.add_profile({
            "browser_kind": "brave",
            "exe_path": r"C:\Fake\brave.exe",
            "user_data_dir": r"C:\Fake\UD",
            "profile_dir": "Dola_1",
            "instance_id": "FC-DL1",
            "group": "Dola组",
        })
        p_px = bm.add_profile({
            "browser_kind": "brave",
            "exe_path": r"C:\Fake\brave.exe",
            "user_data_dir": r"C:\Fake\UD",
            "profile_dir": "PX_1",
            "instance_id": "FC-PX1",
            "group": "PX组",
        })

        srv = _FakePluginServer()
        srv.clients.extend([
            {
                "client_id": "cid_dola_1",
                "instance_id": p_dl["instance_id"],
                "instance_name": "Dola_1",
                "launch_profile_id": p_dl["id"],
                "platform": "dola",
                "secondary_tab": False,
                "logged_in": True,
                "free_quota_available": True,
            },
            {
                "client_id": "cid_px_1",
                "instance_id": p_px["instance_id"],
                "instance_name": "PX_1",
                "launch_profile_id": p_px["id"],
                "platform": "pixverse",
                "secondary_tab": False,
                "logged_in": True,
                "credits": 330,
                "free_quota_available": True,
            },
        ])

        mw = MagicMock()
        mw.browser_manager_model = bm
        mw.browser_manager_tab = _FakeBMTab(bm)

        tab = StoryVideoTabWidget(srv, cm, mw)
        try:
            tab.reload_story_projects()
            tab._set_all_checked(True)
            _pump(app)

            cnt = tab.on_rh_allocate(all_checked=True, silent=True)
            assert cnt == 2, f"Expected 2 tasks (1 Dola + 1 PixVerse), got {cnt}"
            tab.on_rh_start_run(silent=True)
            _pump(app, 30)

            # Both Dola AND PixVerse must have received run_tasks IMMEDIATELY without Dola blocking PixVerse!
            run_cids = [c["cid"] for c in srv.rpc_calls if c["action"] == "run_tasks"]
            assert "cid_dola_1" in run_cids, f"Dola should have received run_tasks: {run_cids}"
            assert "cid_px_1" in run_cids, f"PixVerse MUST NOT be blocked by Dola submitting lock! Got: {run_cids}"
            assert STORY_PLATFORM_DOLA in tab._story_submitting_batches
            assert STORY_PLATFORM_PIXVERSE in tab._story_submitting_batches

            # Verify PluginServer.get_online_clients(platform="flow") excludes pixverse and dola
            real_srv = PluginServer()
            real_srv.clients = {
                "c_flow": {"client_id": "c_flow", "platform": "flow"},
                "c_px": {"client_id": "c_px", "platform": "pixverse"},
                "c_dola": {"client_id": "c_dola", "platform": "dola"},
                "c_rh": {"client_id": "c_rh", "platform": "runninghub"},
            }
            flow_cids = [c["client_id"] for c in real_srv.get_online_clients(platform="flow")]
            assert flow_cids == ["c_flow"], f"Flow platform filter leaked non-flow clients: {flow_cids}"
        finally:
            tab.cleanup()
            tab.close()
    print("PASS - Test 6: Dola submit lock does NOT block PixVerse dispatch & Flow filter excludes pixverse/dola")


if __name__ == "__main__":
    app = QApplication.instance() or QApplication(sys.argv)
    test_1_manual_mode_10_browsers_2_fail_close_reopen_retry_once_then_skip(app)
    test_2_rolling_mode_zero_spares_same_browser_reopen(app)
    test_3_rolling_mode_second_fail_skips_and_advances_to_next_segment(app)
    test_4_flow_sibling_protection_deferred_reopen_and_clear_before_upload(app)
    test_5_reopen_connect_timeout_skips_cleanly_without_hanging(app)
    test_6_dola_submit_lock_does_not_block_pixverse_dispatch_and_flow_filter_excludes_px_dola(app)
    print("\nALL 6 STORY REOPEN-RETRY TESTS PASSED!")
