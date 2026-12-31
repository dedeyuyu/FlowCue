# -*- coding: utf-8 -*-
"""
Unit tests for:
1. BrowserManagerModel: synthetic Local State scan, .lnk parser, groups, URL memory, client matching, reload.
2. BrowserWaveScheduler: multi-wave launch -> connect -> wave_ready -> close -> next wave -> finished & stop().
3. VisualReviewTabWidget: `_format_task_combo_label` sequence-first formatting and combo/view minimum widths.
"""

import json
import sys
import tempfile
from pathlib import Path

from PyQt6.QtCore import QObject, QTimer, Qt, pyqtSignal
from PyQt6.QtWidgets import QApplication

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from models.browser_manager_model import (  # noqa: E402
    BrowserManagerModel,
    DEFAULT_FLOW_URL,
    DEFAULT_RUNNINGHUB_URL,
    attach_launch_profile_tag,
    ensure_flow_url_zh_cn,
    extract_launch_profile_id,
    is_default_flow_url,
    strip_launch_profile_tag,
)
from services.browser_launcher import BrowserWaveScheduler, build_launch_command  # noqa: E402
from views.visual_review_tab import VisualReviewTabWidget, _format_task_combo_label  # noqa: E402


def _pump(app: QApplication, ms: int = 80):
    done = []
    t = QTimer()
    t.setSingleShot(True)
    t.timeout.connect(lambda: done.append(True))
    t.start(max(10, int(ms)))
    while not done:
        app.processEvents()


def test_1_browser_manager_model_scan_lnk_groups_and_memory():
    with tempfile.TemporaryDirectory() as tmp:
        tmp_path = Path(tmp)
        ws_dir = tmp_path / "ws"
        ws_dir.mkdir(parents=True)

        # Synthetic Brave User Data with Local State (NEVER touches real AppData)
        fake_exe = tmp_path / "brave.exe"
        fake_exe.write_bytes(b"MZ")
        ud_dir = tmp_path / "BraveUserData"
        ud_dir.mkdir(parents=True)
        local_state = {
            "profile": {
                "info_cache": {
                    "Profile 1": {"name": "狮子头01", "user_name": "acct01@gmail.com"},
                    "Profile 2": {"name": "狮子头02", "user_name": "acct02@gmail.com"},
                }
            }
        }
        (ud_dir / "Local State").write_text(json.dumps(local_state, ensure_ascii=False), encoding="utf-8")

        model = BrowserManagerModel(ws_dir)
        inst = model.register_installation("Brave Synthetic", str(fake_exe), str(ud_dir), "brave")
        added, updated = model.scan_user_data_profiles(inst)
        assert added == 2 and updated == 0
        assert len(model.profiles) == 2

        p1 = next(p for p in model.profiles if p["profile_dir"] == "Profile 1")
        p2 = next(p for p in model.profiles if p["profile_dir"] == "Profile 2")
        assert p1["browser_kind"] == "brave"
        assert p1["email"] == "acct01@gmail.com"
        assert p1["flow_url"] == DEFAULT_FLOW_URL
        assert p1["runninghub_url"] == DEFAULT_RUNNINGHUB_URL

        # Re-scan keeps custom remark, group, and remembered URLs
        model.update_profile_fields(
            p1["id"],
            remark="主力01",
            group="主力组",
            flow_url="https://flow.google.com/project/proj-abc-123",
            runninghub_url="https://www.runninghub.ai/runow/?id=rh-01",
        )
        added2, _upd2 = model.scan_user_data_profiles(inst)
        assert added2 == 0
        p1_after = model.get_profile(p1["id"])
        assert p1_after["remark"] == "主力01"
        assert p1_after["group"] == "主力组"
        assert p1_after["flow_url"] == "https://flow.google.com/project/proj-abc-123?hl=zh-CN"

        # Fixed-page mode: passive remember_client_url without force=True MUST NOT overwrite URLs
        p_auto_skip, ch_auto_skip = model.remember_client_url({
            "instance_id": "FC-ABCD",
            "email": "acct02@gmail.com",
            "platform": "flow",
            "url": "https://labs.google/fx/zh/tools/flow/project/should-not-auto-save",
        })
        assert (p_auto_skip, ch_auto_skip) == (None, False)
        assert model.get_effective_url(p2, "flow") == DEFAULT_FLOW_URL

        # Explicit save with force=True updates remembered Flow project URL & RunningHub URL
        matched_flow, changed_flow = model.remember_client_url({
            "instance_id": "FC-ABCD",
            "email": "acct02@gmail.com",
            "platform": "flow",
            "url": "https://labs.google/fx/zh/tools/flow/project/flow-proj-999",
        }, force=True)
        assert matched_flow["id"] == p2["id"] and changed_flow is True
        assert model.get_effective_url(p2, "flow") == "https://labs.google/fx/zh/tools/flow/project/flow-proj-999?hl=zh-CN"

        matched_rh, changed_rh = model.remember_client_url({
            "instance_id": "FC-ABCD",
            "platform": "runninghub",
            "url": "https://www.runninghub.ai/runow/?task=custom88",
        }, force=True)
        assert matched_rh["id"] == p2["id"] and changed_rh is True
        assert model.get_effective_url(p2, "runninghub") == "https://www.runninghub.ai/runow/?task=custom88"

        # Shortcut .lnk parser (mock runner) + import
        lnk_dummy = tmp_path / "Chrome-099.lnk"
        lnk_dummy.write_bytes(b"L")
        fake_chrome = tmp_path / "chrome.exe"
        fake_chrome.write_bytes(b"MZ")
        mock_out = json.dumps({
            "TargetPath": str(fake_chrome),
            "Arguments": f'--user-data-dir="{tmp_path / "ChromeUD"}" --profile-directory="Profile 99"',
            "Description": "",
        })
        imp, skip = model.import_shortcut_files([str(lnk_dummy)], group="进口组", _runner=lambda _c: mock_out)
        assert imp == 1 and skip == []
        p99 = next(p for p in model.profiles if p["profile_dir"] == "Profile 99")
        assert p99["browser_kind"] == "chrome"
        assert p99["group"] == "进口组"

        # Build launch command check
        cmd = build_launch_command(p99, model.get_effective_url(p99, "runninghub"))
        assert cmd[0] == str(fake_chrome)
        assert f"--profile-directory=Profile 99" in cmd
        assert DEFAULT_RUNNINGHUB_URL in cmd

        # Persistence reload check
        model2 = BrowserManagerModel(ws_dir)
        assert len(model2.profiles) == 3
        assert "主力组" in model2.groups
        assert model2.get_profile(p2["id"])["instance_id"] == "FC-ABCD"

    print("PASS - Test 1: BrowserManagerModel synthetic scan, .lnk import, URL memory & reload")


class _MockPluginServer(QObject):
    def __init__(self):
        super().__init__()
        self.clients = []

    def get_online_clients(self, platform=None):
        return list(self.clients)

    get_all_clients = get_online_clients


def test_2_wave_scheduler_lifecycle(app: QApplication):
    with tempfile.TemporaryDirectory() as tmp:
        ws = Path(tmp) / "ws"
        ws.mkdir(parents=True)
        model = BrowserManagerModel(ws)
        profs = []
        for i in range(1, 6):
            profs.append(model.add_profile({
                "browser_kind": "brave",
                "exe_path": r"C:\Fake\brave.exe",
                "user_data_dir": rf"C:\Fake\UD",
                "profile_dir": f"Profile {i}",
                "email": f"user{i}@gmail.com",
                "flow_url": f"https://flow.google.com/project/p{i}",
            }))

        srv = _MockPluginServer()
        launched = []
        closed = []

        def fake_launch(p, url):
            launched.append((p["profile_dir"], url))
            # Simulate extension coming online shortly after launch
            srv.clients.append({
                "client_id": f"cid_{p['profile_dir']}",
                "email": p["email"],
                "platform": "flow",
                "secondary_tab": False,
            })
            return True, "ok"

        def fake_close(p, _srv, cid):
            closed.append((p["profile_dir"], cid))
            srv.clients = [c for c in srv.clients if c["client_id"] != cid]
            return True, "closed"

        sched = BrowserWaveScheduler(model, srv, launcher_fn=fake_launch, closer_fn=fake_close)
        ready_waves = []
        finished_events = []

        def on_wave_ready(w_idx, total_w, matched_cids, _wave_profs):
            ready_waves.append((w_idx, total_w, list(matched_cids)))
            QTimer.singleShot(30, lambda: sched.notify_wave_tasks_done(stop_after_close=False))

        sched.wave_ready.connect(on_wave_ready)
        sched.all_finished.connect(lambda ok, msg: finished_events.append((ok, msg)))

        # 5 profiles with wave_size=2 -> 3 waves (2, 2, 1)
        ok = sched.start(
            profs,
            wave_size=2,
            platform="flow",
            stagger_sec=0.02,
            connect_timeout_sec=3.0,
            auto_close_wave=True,
            cooldown_sec=0.04,
        )
        assert ok is True

        deadline = []
        QTimer.singleShot(5000, lambda: deadline.append(True))
        while not finished_events and not deadline:
            _pump(app, 25)

        assert len(finished_events) == 1 and finished_events[0][0] is True
        assert len(ready_waves) == 3
        assert len(ready_waves[0][2]) == 2 and len(ready_waves[1][2]) == 2 and len(ready_waves[2][2]) == 1
        assert len(launched) == 5
        assert ("Profile 3", "https://flow.google.com/project/p3?hl=zh-CN") in launched
        assert len(closed) == 5
        assert srv.clients == []

        # Stop resets state cleanly
        sched.start(profs, wave_size=2, platform="flow", stagger_sec=0.5, connect_timeout_sec=3.0)
        assert sched.is_active() is True
        sched.stop()
        assert sched.is_active() is False

    print("PASS - Test 2: BrowserWaveScheduler multi-wave launch -> connect -> run -> close -> next wave")


def test_3_visual_review_dropdown_formatting_and_widths(app: QApplication):
    # 1) Formatting: index ALWAYS comes first, workspace tag at end
    lbl1 = _format_task_combo_label(
        {"index_str": "01", "col1": "西班牙教堂小天使的祈祷", "col7": "成片"},
        r"D:\ws\01_西班牙教堂小天使的祈祷",
        ws_name="Flow长视频",
        multi_ws=True,
    )
    assert lbl1.startswith("01 · 西班牙教堂小天使的祈祷 - 成片 [Flow长视频]"), f"Unexpected label: {lbl1}"

    lbl2 = _format_task_combo_label(
        {"index_str": "006583", "col1": "006583_游艇学徒故事"},
        r"D:\ws\006583_游艇学徒故事",
        ws_name="Flow长视频",
        multi_ws=True,
    )
    assert lbl2 == "006583 · 游艇学徒故事 [Flow长视频]", f"Unexpected deduped label: {lbl2}"

    lbl3 = _format_task_combo_label({}, r"D:\ws\05_音乐节女孩", ws_name="", multi_ws=False)
    assert lbl3 == "05 · 音乐节女孩", f"Unexpected path fallback label: {lbl3}"

    # 2) Widget combo & popup widths widened
    tab = VisualReviewTabWidget()
    try:
        assert tab.project_combo.minimumWidth() >= 260
        assert tab.project_combo.maximumWidth() >= 460
        assert tab.project_combo.view().minimumWidth() >= 440
    finally:
        tab.cleanup()
        tab.deleteLater()
        _pump(app, 20)

    print("PASS - Test 3: VisualReviewTabWidget index-first task dropdown & widened popup view")


def test_4_remember_online_dialog_natural_sort_and_hosted_group_selection(app: QApplication):
    from services.plugin_server import PluginServer
    from views.browser_manager_tab import BrowserManagerTabWidget, RememberOnlinePagesDialog, WaveRunConfigDialog
    from views.hosted_mode_widget import HostedModeWidget

    # 1) Real PluginServer has get_online_clients, get_all_clients alias & handles get_current_url_response
    ps = PluginServer()
    assert callable(getattr(ps, "get_all_clients", None))
    assert callable(getattr(ps, "query_all_clients_urls", None))
    class _Sig:
        def disconnect(self):
            pass
    class _Sock:
        disconnected = _Sig()
        def sendTextMessage(self, _txt):
            pass
    sock = _Sock()
    ps.clients[sock] = {
        "client_id": "FC-BRAVE1",
        "instance_id": "FC-BRAVE1",
        "platform": "flow",
        "email": "",
        "profile": "BraveUD/Profile 12",
        "socket": sock,
        "remaining_points": 50,
    }
    assert len(ps.get_all_clients()) == 1
    ps.on_message_received(sock, json.dumps({
        "action": "get_current_url_response",
        "request_id": "r1",
        "url": "https://flow.google.com/project/brave-p12-id",
        "platform": "flow",
    }))
    assert ps.get_client("FC-BRAVE1")["url"] == "https://flow.google.com/project/brave-p12-id"

    with tempfile.TemporaryDirectory() as tmp:
        ws = Path(tmp) / "ws"
        ws.mkdir(parents=True)
        model = BrowserManagerModel(ws)
        for pdir in ("Profile 120", "Profile 2", "Profile 12", "Default", "Profile 1"):
            model.add_profile({
                "browser_kind": "brave",
                "exe_path": r"C:\Fake\brave.exe",
                "user_data_dir": r"C:\Fake\BraveUD",
                "profile_dir": pdir,
                "display_name": pdir,
                "group": "Flow专用组" if pdir in ("Profile 2", "Profile 12") else "默认分组",
            })

        tab = BrowserManagerTabWidget(model, ps)
        try:
            # 2) Natural profile sorting check
            ordered_dirs = [p["profile_dir"] for p in tab._filtered_profiles()]
            assert ordered_dirs == ["Default", "Profile 1", "Profile 2", "Profile 12", "Profile 120"], ordered_dirs

            # 3) Explicit Flow / RunningHub URL recording & instance_id binding for emailless Brave profile
            p12 = next(p for p in model.profiles if p["profile_dir"] == "Profile 12")
            tab._recent_launches.append((p12["id"], 9999999999.0))
            dlg = RememberOnlinePagesDialog(model, ps, recent_launches=tab._recent_launches)
            try:
                dlg._poll_timer.stop()
                assert dlg.tbl_online.rowCount() == 1
                idx_flow = dlg.combo_target_mode.findData("flow")
                dlg.combo_target_mode.setCurrentIndex(idx_flow)
                saved, _msg = dlg.save_selected()
                assert saved == 1
                p12_after = model.get_profile(p12["id"])
                assert p12_after["flow_url"] == "https://flow.google.com/project/brave-p12-id?hl=zh-CN"
                assert p12_after["instance_id"] == "FC-BRAVE1"

                # Now switch explicit target to runninghub & record a RH URL
                ps.clients[sock]["url"] = "https://www.runninghub.ai/runow/?project=rh88"
                dlg.refresh_rows()
                dlg.combo_target_mode.setCurrentIndex(dlg.combo_target_mode.findData("runninghub"))
                saved2, _ = dlg.save_selected()
                assert saved2 == 1
                assert model.get_profile(p12["id"])["runninghub_url"] == "https://www.runninghub.ai/runow/?project=rh88"
            finally:
                dlg.close()
                dlg.deleteLater()

            # 4) HostedModeWidget browser group selector persistence & WaveRunConfigDialog pre-selection
            class _FakeMW(QObject):
                def __init__(self, ws_dir, b_tab, b_model):
                    super().__init__()
                    self.workspace_dir = str(ws_dir)
                    self.browser_manager_tab = b_tab
                    self.browser_manager_model = b_model
                    self.config_manager = None
                    self.template_manager = None
                    self.workspace_pages = []
                    self.active_workspace = None
                def get_all_workspaces(self):
                    return []

            mw = _FakeMW(ws, tab, model)
            hosted = HostedModeWidget(ps, mw)
            try:
                idx_grp = hosted.combo_flow_browser_group.findData("Flow专用组")
                assert idx_grp >= 0
                hosted.combo_flow_browser_group.setCurrentIndex(idx_grp)
                assert hosted.flow_wave_group == "Flow专用组"
                hosted._save_settings()

                # Reload hosted widget -> verifies persisted flow_wave_group
                hosted2 = HostedModeWidget(ps, mw)
                try:
                    assert hosted2.flow_wave_group == "Flow专用组"
                    assert hosted2.combo_flow_browser_group.currentData() == "Flow专用组"
                    groups, counts, chk_cnt, tot_cnt = hosted2._browser_group_stats()
                    assert counts["Flow专用组"] == 2
                    wdlg = WaveRunConfigDialog(
                        groups=groups,
                        checked_count=chk_cnt,
                        total_count=tot_cnt,
                        platform_label="Flow 全局托管",
                        default_group=hosted2.flow_wave_group,
                        group_counts=counts,
                    )
                    try:
                        assert wdlg.values()["group_name"] == "Flow专用组"
                    finally:
                        wdlg.deleteLater()
                finally:
                    hosted2.cleanup()
                    hosted2.deleteLater()
            finally:
                hosted.cleanup()
                hosted.deleteLater()
        finally:
            tab.cleanup()
            tab.deleteLater()
            _pump(app, 25)

    print("PASS - Test 4: RememberOnlinePagesDialog, natural sort & HostedMode group wave selection")


def test_5_flow_url_zh_cn_normalization_and_batch_apply(app: QApplication):
    from services.plugin_server import PluginServer
    from views.browser_manager_tab import BrowserManagerTabWidget

    # 1) Default URLs MUST remain untouched
    assert is_default_flow_url("") is True
    assert is_default_flow_url(DEFAULT_FLOW_URL) is True
    assert is_default_flow_url("https://labs.google/fx/tools/flow") is True
    assert is_default_flow_url("https://labs.google/fx/en/tools/flow/") is True
    assert is_default_flow_url("https://flow.google.com/") is True
    assert ensure_flow_url_zh_cn(DEFAULT_FLOW_URL) == DEFAULT_FLOW_URL
    assert ensure_flow_url_zh_cn("https://labs.google/fx/tools/flow") == "https://labs.google/fx/tools/flow"

    # 2) Non-default project URLs get ?hl=zh-CN without duplicating existing hl=zh-CN
    assert (
        ensure_flow_url_zh_cn("https://labs.google/fx/tools/flow/project/p1")
        == "https://labs.google/fx/tools/flow/project/p1?hl=zh-CN"
    )
    assert (
        ensure_flow_url_zh_cn("https://labs.google/fx/zh/tools/flow/project/p2?foo=1")
        == "https://labs.google/fx/zh/tools/flow/project/p2?foo=1&hl=zh-CN"
    )
    assert (
        ensure_flow_url_zh_cn("https://flow.google.com/project/p3#top")
        == "https://flow.google.com/project/p3?hl=zh-CN#top"
    )
    already = "https://labs.google/fx/zh/tools/flow/project/p4?hl=zh-CN"
    assert ensure_flow_url_zh_cn(already) == already
    already_q = "https://labs.google/fx/zh/tools/flow/project/p5?foo=1&hl=zh-CN"
    assert ensure_flow_url_zh_cn(already_q) == already_q

    # 3) Batch check counts + legacy JSON auto-upgrade on load + UI button wiring
    with tempfile.TemporaryDirectory() as tmp:
        ws = Path(tmp) / "ws"
        ws.mkdir(parents=True)
        legacy_payload = {
            "version": 1,
            "installations": [],
            "groups": ["默认分组"],
            "profiles": [
                {"id": "p_raw", "profile_dir": "Default", "flow_url": DEFAULT_FLOW_URL},
                {"id": "p_has", "profile_dir": "Profile 1", "flow_url": "https://flow.google.com/project/a?hl=zh-CN"},
                {"id": "p_add", "profile_dir": "Profile 2", "flow_url": "https://flow.google.com/project/b"},
            ],
            "defaults": {"flow_url": DEFAULT_FLOW_URL, "runninghub_url": DEFAULT_RUNNINGHUB_URL},
        }
        (ws / ".browser_manager.json").write_text(json.dumps(legacy_payload, ensure_ascii=False), encoding="utf-8")

        model = BrowserManagerModel(ws)
        assert model.get_profile("p_raw")["flow_url"] == DEFAULT_FLOW_URL
        assert model.get_profile("p_has")["flow_url"] == "https://flow.google.com/project/a?hl=zh-CN"
        assert model.get_profile("p_add")["flow_url"] == "https://flow.google.com/project/b?hl=zh-CN"

        # Inject one un-normalized in-memory entry to verify batch method counts directly
        model.profiles.append(model._normalize_profile({
            "id": "p_unnorm",
            "profile_dir": "Profile 3",
            "flow_url": "https://labs.google/fx/tools/flow/project/c",
        }))
        upd, skip_ex, skip_def = model.apply_zh_cn_to_all_flow_urls()
        assert (upd, skip_ex, skip_def) == (1, 2, 1), (upd, skip_ex, skip_def)
        assert model.get_profile("p_unnorm")["flow_url"] == "https://labs.google/fx/tools/flow/project/c?hl=zh-CN"

        ps = PluginServer()
        tab = BrowserManagerTabWidget(model, ps)
        try:
            assert hasattr(tab, "btn_page_settings")
            assert callable(tab.on_open_page_settings)
            assert callable(tab.on_apply_flow_zh_cn)
        finally:
            tab.cleanup()
            tab.deleteLater()
            _pump(app, 20)

    print("PASS - Test 5: Flow ?hl=zh-CN URL normalization, skip-default/existing & batch button")


def test_6_shared_brave_matching_autobind_colors_and_dialog(app: QApplication):
    import subprocess
    import time as _time
    from unittest.mock import patch
    from services import browser_closer as bc
    from services.plugin_server import PluginServer
    from views.browser_manager_tab import BrowserManagerTabWidget, RememberOnlinePagesDialog

    # 1) IPv6 netstat -ano parsing
    fake_netstat = (
        "活动连接\r\n"
        "  协议  本地地址          外部地址        状态           PID\r\n"
        "  TCP    127.0.0.1:18188        0.0.0.0:0              LISTENING       1111\r\n"
        "  TCP    [::1]:54321            [::1]:18188            ESTABLISHED     4321\r\n"
    ).encode("utf-8")
    with patch.object(subprocess, "check_output", return_value=fake_netstat) as m_chk:
        pm = bc._refresh_port_map()
        assert m_chk.call_args[0][0] == ["netstat", "-ano"]
        assert pm.get(54321) == 4321, pm

    # 2) Shared Brave user_data_dir: Profile 19 with distinct email/instance_id MUST NOT collide onto Profile 1
    with tempfile.TemporaryDirectory() as tmp:
        ws = Path(tmp) / "ws"
        ws.mkdir(parents=True)
        model = BrowserManagerModel(ws)
        p1 = model.add_profile({
            "browser_kind": "brave",
            "exe_path": r"C:\Fake\brave.exe",
            "user_data_dir": r"C:\Fake\BraveUD",
            "profile_dir": "Profile 1",
            "email": "zhangcaihua5627@gmail.com",
            "flow_url": "https://flow.google.com/project/p1-id",
            "instance_id": "FC-PROF1",
        })
        p19 = model.add_profile({
            "browser_kind": "brave",
            "exe_path": r"C:\Fake\brave.exe",
            "user_data_dir": r"C:\Fake\BraveUD",
            "profile_dir": "Profile 19",
            "email": "",
            "runninghub_url": "https://www.runninghub.ai/runow/project/rh19",
        })

        # Simulate OS process cmdline falsely reporting Profile 1 for a socket actually from Profile 19
        spoofed_client = {
            "client_id": "FC-ZXX8J",
            "instance_id": "FC-ZXX8J",
            "email": "danc08315@gmail.com",
            "user_data_dir": r"C:\Fake\BraveUD",
            "profile_dir": "Profile 1",
            "platform": "flow",
            "url": "https://flow.google.com/project/6d621ac9?hl=zh-CN",
        }
        assert model.match_client_to_profile(spoofed_client) is None

        ps = PluginServer()
        tab = BrowserManagerTabWidget(model, ps)
        try:
            # 3) Recent launch binds unmatched instance_id onto Profile 19 & marks online WITHOUT overwriting URLs
            tab._recent_launches.append((p19["id"], _time.time()))
            class _Sock:
                def sendTextMessage(self, _t):
                    pass
            s19 = _Sock()
            ps.clients[s19] = dict(spoofed_client, socket=s19)
            tab.on_client_online_or_updated(ps.clients[s19])
            p19_after = model.get_profile(p19["id"])
            assert p19_after["instance_id"] == "FC-ZXX8J"
            assert p19_after["email"] == "danc08315@gmail.com"
            assert p19_after["flow_url"] == DEFAULT_FLOW_URL  # fixed-page mode: NOT auto-saved on connect!
            # Explicit save via remember_url_for_profile stores Flow URL
            model.remember_url_for_profile(p19["id"], "https://flow.google.com/project/6d621ac9?hl=zh-CN", "flow")
            assert p19_after["flow_url"] == "https://flow.google.com/project/6d621ac9?hl=zh-CN"

            # Add one default profile to contrast cell colors
            p20 = model.add_profile({
                "browser_kind": "brave",
                "exe_path": r"C:\Fake\brave.exe",
                "user_data_dir": r"C:\Fake\BraveUD",
                "profile_dir": "Profile 20",
            })
            tab.refresh_table()
            r1 = tab._visible_profile_ids.index(p1["id"])
            r19 = tab._visible_profile_ids.index(p19["id"])
            r20 = tab._visible_profile_ids.index(p20["id"])
            assert tab.tbl_profiles.item(r19, tab.COL_STATUS).text() == "🟢 在线 (Flow)"
            assert tab.tbl_profiles.item(r1, tab.COL_STATUS).text() == "⚪ 离线"
            # Three-color dot UserRole metadata replaces raw URL columns
            dots19 = tab.tbl_profiles.item(r19, tab.COL_MEM_DOTS).data(Qt.ItemDataRole.UserRole)
            dots20 = tab.tbl_profiles.item(r20, tab.COL_MEM_DOTS).data(Qt.ItemDataRole.UserRole)
            assert dots19["flow_mem"] is True and dots19["rh_mem"] is True and dots19["gpt_mem"] is False
            assert dots20["flow_mem"] is False and dots20["rh_mem"] is False and dots20["gpt_mem"] is False

            # 4) RememberOnlinePagesDialog removes stale Worker_1 row & pre-selects highlighted profile
            s_new = _Sock()
            ps.clients = {
                s_new: {
                    "client_id": "Worker_1",
                    "platform": "flow",
                    "email": "",
                    "url": "https://flow.google.com/project/new-tab",
                }
            }
            dlg = RememberOnlinePagesDialog(
                model,
                ps,
                selected_profile_ids=[p20["id"]],
            )
            try:
                dlg._poll_timer.stop()
                assert dlg._row_cids == ["Worker_1"]
                assert dlg._combo_selected_pid(dlg._row_combos[0]) == p20["id"]
                assert dlg.tbl_online.columnCount() == 6

                # Simulate Worker_1 getting identified as FC-NEWID -> Worker_1 row MUST disappear!
                ps.clients[s_new]["client_id"] = "FC-NEWID"
                ps.clients[s_new]["instance_id"] = "FC-NEWID"
                dlg.refresh_rows()
                assert dlg._row_cids == ["FC-NEWID"]
                assert dlg.tbl_online.rowCount() == 1
            finally:
                dlg.close()
                dlg.deleteLater()
        finally:
            tab.cleanup()
            tab.deleteLater()
            _pump(app, 25)

    print("PASS - Test 6: Shared Brave matching, IPv6 netstat, auto-bind, colors & live dialog")


def test_7_no_off_by_one_shift_launch_tag_and_shared_ud_isolation(app: QApplication):
    import time as _time
    from services.plugin_server import PluginServer
    from views.browser_manager_tab import BrowserManagerTabWidget, RememberOnlinePagesDialog

    # 1) Launch tag (#fc_pid=...) round-trip and clean URL preservation
    raw_u = "https://flow.google.com/project/p16?hl=zh-CN"
    tagged_u = attach_launch_profile_tag(raw_u, "prof_16")
    assert tagged_u == "https://flow.google.com/project/p16?hl=zh-CN#fc_pid=prof_16", tagged_u
    lpid, clean_u = extract_launch_profile_id(tagged_u)
    assert (lpid, clean_u) == ("prof_16", raw_u), (lpid, clean_u)

    tagged_existing_hash = attach_launch_profile_tag("https://www.runninghub.ai/runow/#view=chat", "prof_16")
    assert tagged_existing_hash == "https://www.runninghub.ai/runow/#view=chat&fc_pid=prof_16"
    assert extract_launch_profile_id(tagged_existing_hash) == ("prof_16", "https://www.runninghub.ai/runow/#view=chat")
    assert strip_launch_profile_tag(tagged_u) == raw_u

    # 2) Shared User Data: unbound Profile 1 & Profile 16 MUST NOT match by spoofed (user_data_dir, profile_dir),
    # whereas an isolated single-profile User Data directory still matches cleanly.
    with tempfile.TemporaryDirectory() as tmp:
        ws = Path(tmp) / "ws"
        ws.mkdir(parents=True)
        model = BrowserManagerModel(ws)
        shared_profs = []
        # Create Default + Profile 1..18 under same shared User Data
        p_def = model.add_profile({
            "browser_kind": "brave",
            "exe_path": r"C:\Fake\brave.exe",
            "user_data_dir": r"C:\Fake\SharedBraveUD",
            "profile_dir": "Default",
            "display_name": "Default",
        })
        shared_profs.append(p_def)
        for i in range(1, 19):
            shared_profs.append(model.add_profile({
                "browser_kind": "brave",
                "exe_path": r"C:\Fake\brave.exe",
                "user_data_dir": r"C:\Fake\SharedBraveUD",
                "profile_dir": f"Profile {i}",
                "display_name": f"用户{i}",
            }))
        p_iso = model.add_profile({
            "browser_kind": "chrome",
            "exe_path": r"C:\Fake\chrome.exe",
            "user_data_dir": r"C:\Fake\IsolatedChrome1",
            "profile_dir": "Default",
            "display_name": "独立Chrome",
        })

        p1 = next(p for p in model.profiles if p["profile_dir"] == "Profile 1")
        p15 = next(p for p in model.profiles if p["profile_dir"] == "Profile 15")
        p16 = next(p for p in model.profiles if p["profile_dir"] == "Profile 16")
        p17 = next(p for p in model.profiles if p["profile_dir"] == "Profile 17")

        # Launch command with attach_profile_tag=True appends #fc_pid=<id>
        cmd16 = build_launch_command(p16, "https://www.runninghub.ai/runow/", attach_profile_tag=True)
        assert f"https://www.runninghub.ai/runow/#fc_pid={p16['id']}" in cmd16

        # Spoofed shared User Data profile_dir ("Default") MUST NOT hijack p_def
        assert model.match_client_to_profile({
            "client_id": "FC-SH16",
            "instance_id": "FC-SH16",
            "email": "",
            "user_data_dir": r"C:\Fake\SharedBraveUD",
            "profile_dir": "Default",
        }) is None

        # Isolated single-profile User Data DOES match
        assert model.match_client_to_profile({
            "client_id": "FC-ISO",
            "instance_id": "FC-ISO",
            "email": "",
            "user_data_dir": r"C:\Fake\IsolatedChrome1",
            "profile_dir": "Default",
        })["id"] == p_iso["id"]

        ps = PluginServer()
        tab = BrowserManagerTabWidget(model, ps)
        try:
            class _Sock:
                def sendTextMessage(self, _t):
                    pass

            # 3) Multi-launch race without #fc_pid MUST NOT bind P15's client onto P17 (reversed order bug)!
            now = _time.time()
            tab._recent_launches = [(p15["id"], now), (p16["id"], now), (p17["id"], now)]
            tab.on_client_online_or_updated({
                "client_id": "FC-NO-TAG",
                "instance_id": "FC-NO-TAG",
                "email": "",
                "platform": "flow",
                "url": "https://flow.google.com/project/mystery",
            })
            assert model.get_profile(p17["id"])["instance_id"] == ""
            assert model.get_profile(p16["id"])["instance_id"] == ""
            assert model.get_profile(p15["id"])["instance_id"] == ""

            # 4) Poisoned old shifted binding (FC-P16 stuck on P17) self-heals when P16 connects via #fc_pid,
            #    while fixed-page mode keeps flow_url / runninghub_url untouched until explicitly saved!
            model.update_profile_fields(p17["id"], instance_id="FC-P16")
            s16 = _Sock()
            ps.clients[s16] = {
                "client_id": "Worker_16",
                "name": "Worker_16",
                "remaining_points": 0,
                "socket": s16,
            }
            ps.on_message_received(s16, json.dumps({
                "type": "online",
                "client_id": "FC-P16",
                "instance_id": "FC-P16",
                "email": "user16@gmail.com",
                "platform": "flow",
                "url": f"https://flow.google.com/project/p16-real#fc_pid={p16['id']}",
            }))
            # PluginServer strips #fc_pid from stored url and preserves launch_profile_id
            assert ps.clients[s16]["url"] == "https://flow.google.com/project/p16-real"
            assert ps.clients[s16]["launch_profile_id"] == p16["id"]

            tab.on_client_online_or_updated(ps.clients[s16])
            assert model.get_profile(p16["id"])["instance_id"] == "FC-P16"
            assert model.get_profile(p16["id"])["flow_url"] == DEFAULT_FLOW_URL  # fixed-page: NOT auto-overwritten!
            assert model.get_profile(p17["id"])["instance_id"] == ""  # self-healed!

            # 5) Reversed launch completions WITH launch_profile_id sync instance_id accurately WITHOUT auto-overwriting URLs
            tab.on_client_online_or_updated({
                "client_id": "FC-P17",
                "instance_id": "FC-P17",
                "launch_profile_id": p17["id"],
                "platform": "runninghub",
                "url": f"https://www.runninghub.ai/runow/17#fc_pid={p17['id']}",
            })
            tab.on_client_online_or_updated({
                "client_id": "FC-P15",
                "instance_id": "FC-P15",
                "launch_profile_id": p15["id"],
                "platform": "flow",
                "url": f"https://flow.google.com/project/p15-real#fc_pid={p15['id']}",
            })
            assert model.get_profile(p17["id"])["instance_id"] == "FC-P17"
            assert model.get_profile(p17["id"])["runninghub_url"] == DEFAULT_RUNNINGHUB_URL
            assert model.get_profile(p15["id"])["instance_id"] == "FC-P15"
            assert model.get_profile(p15["id"])["flow_url"] == DEFAULT_FLOW_URL

            # Explicit save fixes P16 Flow URL, and subsequent browsing to another URL does NOT overwrite it!
            model.remember_url_for_profile(p16["id"], "https://flow.google.com/project/fixed-16", "flow")
            assert model.get_profile(p16["id"])["flow_url"] == "https://flow.google.com/project/fixed-16?hl=zh-CN"
            tab.on_client_online_or_updated({
                "client_id": "FC-P16",
                "instance_id": "FC-P16",
                "platform": "flow",
                "url": "https://flow.google.com/project/temp-browsing-other",
            })
            assert model.get_profile(p16["id"])["flow_url"] == "https://flow.google.com/project/fixed-16?hl=zh-CN"

            # Legacy defaults auto_remember_urls=True in saved JSON is downgraded to False on load()
            raw_saved = json.loads(model.file_path.read_text(encoding="utf-8"))
            raw_saved["defaults"]["auto_remember_urls"] = True
            model.file_path.write_text(json.dumps(raw_saved, ensure_ascii=False), encoding="utf-8")
            reloaded_model = BrowserManagerModel(ws)
            assert reloaded_model.defaults["auto_remember_urls"] is False

            # 6) RememberOnlinePagesDialog combo items have NO misleading `16. 用户15` prefix
            ps.clients = {
                s16: {
                    "client_id": "FC-NEW-UNBOUND",
                    "instance_id": "FC-NEW-UNBOUND",
                    "platform": "runninghub",
                    "email": "",
                    "url": "https://www.runninghub.ai/runow/project/rh16",
                }
            }
            dlg = RememberOnlinePagesDialog(model, ps)
            try:
                dlg._poll_timer.stop()
                cb = dlg._row_combos[0]
                item_texts = [cb.itemText(i) for i in range(cb.count())]
                assert any(t.startswith("用户16 [Profile 16]") for t in item_texts), item_texts[:5]
                assert not any(t.startswith("16. 用户15") for t in item_texts), item_texts[14:19]
                idx_16 = cb.findData(p16["id"])
                cb.setCurrentIndex(idx_16)
                saved, _ = dlg.save_selected()
                assert saved == 1
                assert model.get_profile(p16["id"])["runninghub_url"] == "https://www.runninghub.ai/runow/project/rh16"
                assert model.get_profile(p16["id"])["instance_id"] == "FC-NEW-UNBOUND"
            finally:
                dlg.close()
                dlg.deleteLater()

            # 7) Data recovery helpers: clear_instance_bindings & reset_profile_urls
            cleared = model.clear_instance_bindings([p15["id"], p16["id"]])
            assert cleared == 2
            assert model.get_profile(p15["id"])["instance_id"] == ""
            assert model.get_profile(p16["id"])["instance_id"] == ""
            reset_cnt = model.reset_profile_urls([p16["id"]])
            assert reset_cnt == 1
            assert model.get_profile(p16["id"])["flow_url"] == DEFAULT_FLOW_URL
            assert model.get_profile(p16["id"])["runninghub_url"] == DEFAULT_RUNNINGHUB_URL
        finally:
            tab.cleanup()
            tab.deleteLater()
            _pump(app, 25)

    print("PASS - Test 7: No off-by-one shift, #fc_pid launch tag, shared UD isolation & self-healing")


def test_8_multi_tag_groups_dots_extended_selection_and_page_settings(app: QApplication):
    """v1.5.1：浏览器多标签分组共存、三色记忆点、Ctrl/Shift/拖拽多选同步及统一网页设置弹窗。"""
    from PyQt6.QtWidgets import QAbstractItemView
    from PyQt6.QtCore import QItemSelectionModel
    from services.plugin_server import PluginServer
    from views.browser_manager_tab import BrowserManagerTabWidget, BrowserPageSettingsDialog

    with tempfile.TemporaryDirectory() as tmp:
        ws = Path(tmp) / "ws"
        ws.mkdir(parents=True)
        model = BrowserManagerModel(ws)
        p1 = model.add_profile({"profile_dir": "Profile 1", "remark": "主力A"})
        p2 = model.add_profile({"profile_dir": "Profile 2", "remark": "主力B"})
        p3 = model.add_profile({"profile_dir": "Profile 3", "remark": "主力C"})

        ps = PluginServer()
        tab = BrowserManagerTabWidget(model, ps)
        try:
            assert tab.tbl_profiles.selectionMode() == QAbstractItemView.SelectionMode.ExtendedSelection
            assert tab.minimumSizeHint().width() <= 1050

            # 1) 多选 p1 和 p2（模拟 Ctrl / Shift / 拖拽多选）
            sel_m = tab.tbl_profiles.selectionModel()
            r1 = tab._visible_profile_ids.index(p1["id"])
            r2 = tab._visible_profile_ids.index(p2["id"])
            sel_m.select(tab.tbl_profiles.model().index(r1, 0), QItemSelectionModel.SelectionFlag.Select | QItemSelectionModel.SelectionFlag.Rows)
            sel_m.select(tab.tbl_profiles.model().index(r2, 0), QItemSelectionModel.SelectionFlag.Select | QItemSelectionModel.SelectionFlag.Rows)
            app.processEvents()
            assert tab._checked_ids == {p1["id"], p2["id"]}

            # 2) 同时打上 3 个平台标签（Flow分组 + RunningHub分组 + ChatGPT分组）
            for grp in ("Flow分组", "RunningHub分组", "ChatGPT分组"):
                tab._on_quick_tag_clicked(grp)
                assert tab._checked_ids == {p1["id"], p2["id"]}  # 保持选中不丢失

            assert model.get_profile_groups(model.get_profile(p1["id"])) == ["Flow分组", "RunningHub分组", "ChatGPT分组"]
            assert len(tab.get_profiles_for_wave(group_name="Flow分组")) == 2
            assert len(tab.get_profiles_for_wave(group_name="RunningHub分组")) == 2
            assert len(tab.get_profiles_for_wave(group_name="ChatGPT分组")) == 2

            # 再次点击 RunningHub分组 从选中的 p1, p2 中移除该标签，其余两个保留
            tab._on_quick_tag_clicked("RunningHub分组")
            assert model.get_profile_groups(model.get_profile(p1["id"])) == ["Flow分组", "ChatGPT分组"]

            # 3) BrowserPageSettingsDialog 统一设置 Flow / RH / GPT 记忆页与 ?hl=zh-CN 开关
            dlg = BrowserPageSettingsDialog(model, selected_ids=[p1["id"], p3["id"]], filtered_ids=[p1["id"], p2["id"], p3["id"]], parent=tab)
            try:
                dlg.chk_apply_flow.setChecked(True)
                dlg.edt_flow_url.setText("https://flow.google.com/project/xyz123")
                dlg.chk_apply_rh.setChecked(True)
                dlg.edt_rh_url.setText("https://www.runninghub.ai/runow/project/rh123")
                dlg.chk_apply_gpt.setChecked(True)
                dlg.edt_gpt_url.setText("https://chatgpt.com/g/g-test")
                dlg._on_apply_batch_urls()
                assert dlg.applied_any is True

                assert model.get_profile(p1["id"])["flow_url"] == "https://flow.google.com/project/xyz123?hl=zh-CN"
                assert model.get_profile(p3["id"])["runninghub_url"] == "https://www.runninghub.ai/runow/project/rh123"
                assert model.get_profile(p3["id"])["gpt_url"] == "https://chatgpt.com/g/g-test"
                assert model.get_profile(p2["id"])["flow_url"] == DEFAULT_FLOW_URL

                # 刷新表格后验证三色记忆点数据
                tab.refresh_table()
                row1 = tab._visible_profile_ids.index(p1["id"])
                dots1 = tab.tbl_profiles.item(row1, tab.COL_MEM_DOTS).data(Qt.ItemDataRole.UserRole)
                assert dots1["flow_mem"] is True and dots1["rh_mem"] is True and dots1["gpt_mem"] is True
            finally:
                dlg.close()
                dlg.deleteLater()
        finally:
            tab.cleanup()
            tab.deleteLater()
            _pump(app, 20)

    print("PASS - Test 8: Multi-tag groups, 3-color memory dots, ExtendedSelection & unified PageSettingsDialog")


def test_9_v163_flow_points_and_rh_daily_tracking(app):
    from datetime import date, timedelta
    from views.browser_manager_tab import BrowserManagerTabWidget
    from views.hosted_mode_widget import HostedModeWidget

    class _MockPs(QObject):
        points_updated_signal = pyqtSignal(dict)
        clients_changed = pyqtSignal()
        client_connected_signal = pyqtSignal(dict)
        client_updated_signal = pyqtSignal(dict)
        client_disconnected_signal = pyqtSignal(str)
        rpc_response_signal = pyqtSignal(dict)
        batch_finished_signal = pyqtSignal(dict)
        log_signal = pyqtSignal(str)
        upload_progress_signal = pyqtSignal(dict)
        task_status_signal = pyqtSignal(dict)
        hosted_event_signal = pyqtSignal(dict)

        def __init__(self):
            super().__init__()
            self.clients = []
            self.rpc_calls = []

        def is_running(self):
            return True

        def set_instance_name(self, *_args, **_kwargs):
            pass

        def get_online_clients(self, platform=None):
            if platform:
                return [dict(c) for c in self.clients if c.get("platform") == platform and not c.get("secondary_tab")]
            return [dict(c) for c in self.clients]

        def get_all_clients(self, platform=None):
            return self.get_online_clients(platform=platform)

        def get_client(self, cid):
            return next((c for c in self.clients if c.get("client_id") == cid), None)

        def send_rpc_action(self, cid, action, params):
            self.rpc_calls.append((cid, action, params))
            return True

        def query_all_clients_points(self, platform=None):
            pass

    with tempfile.TemporaryDirectory() as tmp:
        ws = Path(tmp) / "ws"
        ws.mkdir(parents=True, exist_ok=True)
        model = BrowserManagerModel(ws)
        fake_exe = Path(tmp) / "chrome.exe"
        fake_exe.write_bytes(b"MZ")
        p1 = model.add_profile({"name": "F1", "profile_dir": "P1", "browser_kind": "chrome", "exe_path": str(fake_exe), "user_data_dir": str(ws / "ud1"), "email": "f1@gmail.com", "instance_id": "FC-F1"})
        p2 = model.add_profile({"name": "F2", "profile_dir": "P2", "browser_kind": "chrome", "exe_path": str(fake_exe), "user_data_dir": str(ws / "ud2"), "email": "f2@gmail.com", "instance_id": "FC-F2"})
        p3 = model.add_profile({"name": "F3", "profile_dir": "P3", "browser_kind": "chrome", "exe_path": str(fake_exe), "user_data_dir": str(ws / "ud3"), "email": "f3@gmail.com", "instance_id": "FC-F3"})
        p_untouched = model.add_profile({"name": "Untouched", "profile_dir": "P4", "browser_kind": "chrome", "exe_path": str(fake_exe), "user_data_dir": str(ws / "ud4"), "email": "f4@gmail.com"})

        today_s = model.today_str()
        tomorrow_s = (date.today() + timedelta(days=1)).isoformat()

        # 1) Flow points persistence, wave filter (skip < min_points, order known sufficient before unchecked), and next-day reset
        model.record_flow_points(p1, 5, date_str=today_s, now_str="10:00:00")
        model.record_flow_points(p2, 45, date_str=today_s, now_str="10:01:00")
        reloaded = BrowserManagerModel(ws)
        assert reloaded.get_today_flow_points(p1["id"], date_str=today_s) == (5, "10:00:00")
        assert reloaded.get_today_flow_points(p2["id"], date_str=today_s) == (45, "10:01:00")
        assert reloaded.get_today_flow_points(p3["id"], date_str=today_s) == (None, "")
        assert reloaded.get_today_flow_points(p1["id"], date_str=tomorrow_s) == (None, "")

        kept, skipped = reloaded.filter_and_order_flow_profiles_for_wave([p1, p3, p2], min_points=15, date_str=today_s)
        assert [x["id"] for x in skipped] == [p1["id"]]
        assert [x["id"] for x in kept] == [p2["id"], p3["id"]]

        # Next day: P1 is no longer skipped
        kept_next, skipped_next = reloaded.filter_and_order_flow_profiles_for_wave([p1, p2], min_points=15, date_str=tomorrow_s)
        assert len(skipped_next) == 0 and len(kept_next) == 2

        # 2) RunningHub H3 daily usage persistence & next-day reset
        assert reloaded.record_rh_used_today(p1, date_str=today_s, now_str="10:05:00") is True
        reloaded2 = BrowserManagerModel(ws)
        assert reloaded2.is_rh_used_today(p1["id"], date_str=today_s) is True
        assert reloaded2.is_rh_used_today(p1["id"], date_str=tomorrow_s) is False

        # 3) BrowserManagerTab respects points_known gate, displays today's Flow/RH badges, keeps untouched profiles as exact "⚪ 离线"
        ps = _MockPs()
        mw = type("_MW", (), {"workspace_dir": str(ws), "browser_manager_model": reloaded2})()
        tab = BrowserManagerTabWidget(reloaded2, ps, mw)
        mw.browser_manager_tab = tab
        try:
            # Update without points_known=True must NOT overwrite recorded 45 pts with 0
            tab.on_client_online_or_updated({"client_id": "FC-F2", "instance_id": "FC-F2", "email": "f2@gmail.com", "platform": "flow", "remaining_points": 0, "points_known": False})
            assert reloaded2.get_today_flow_points(p2["id"], date_str=today_s)[0] == 45

            tab.refresh_table()
            row_p1 = tab._visible_profile_ids.index(p1["id"])
            row_p2 = tab._visible_profile_ids.index(p2["id"])
            row_u = tab._visible_profile_ids.index(p_untouched["id"])
            q_p1 = tab.tbl_profiles.item(row_p1, tab.COL_QUOTA).data(Qt.ItemDataRole.UserRole)
            q_p2 = tab.tbl_profiles.item(row_p2, tab.COL_QUOTA).data(Qt.ItemDataRole.UserRole)
            q_u = tab.tbl_profiles.item(row_u, tab.COL_QUOTA).data(Qt.ItemDataRole.UserRole)
            st_u = tab.tbl_profiles.item(row_u, tab.COL_STATUS).text()
            assert q_p1["flow"]["points"] == 5 and q_p1["rh"]["state"] == "used", q_p1
            assert q_p2["flow"]["points"] == 45 and q_p2["rh"]["state"] == "untested", q_p2
            assert q_u["flow"]["state"] == "untested" and q_u["rh"]["state"] == "untested" and q_u["gpt"]["state"] == "untested", q_u
            assert st_u == "⚪ 离线", f"Untouched profile must remain exact '⚪ 离线', got {st_u!r}"

            # 4) HostedModeWidget post-wave get_points RPC refresh before closing wave
            ps.clients = [{
                "client_id": "FC-F2",
                "instance_id": "FC-F2",
                "email": "f2@gmail.com",
                "platform": "flow",
                "points_known": True,
                "remaining_points": 45,
                "points_updated_at": 100.0,
                "secondary_tab": False,
            }]
            hosted = HostedModeWidget(ps, mw)
            try:
                closed_calls = []
                fake_sched = type("_FakeSched", (), {
                    "is_active": lambda _s: True,
                    "notify_wave_tasks_done": lambda _s, stop_after_close=False: closed_calls.append(stop_after_close),
                    "stop": lambda _s: None,
                })()
                hosted.flow_wave_active = True
                hosted._flow_wave_scheduler = fake_sched
                hosted._flow_wave_ready_cids = {"FC-F2"}
                hosted._refresh_flow_wave_points_then_close(stop_after_close=True)
                assert any(
                    cid == "FC-F2" and act == "get_points" and isinstance(params, dict) and params.get("force") is True
                    for cid, act, params in ps.rpc_calls
                ), f"Expected forced get_points RPC for FC-F2, got {ps.rpc_calls}"
                assert closed_calls == [], "Must wait for post-wave get_points reply before closing"

                ps.clients[0]["remaining_points"] = 30
                ps.clients[0]["points_updated_at"] = 200.0
                hosted._poll_post_wave_points_refresh()
                assert closed_calls == [True], "Must trigger notify_wave_tasks_done once points refresh completes"
                assert reloaded2.get_today_flow_points(p2["id"], date_str=today_s)[0] == 30
            finally:
                hosted.cleanup()
                hosted.close()

            # 5) Clear today daily records for p1
            cleared = reloaded2.clear_today_daily_records([p1["id"]], date_str=today_s)
            assert cleared >= 1
            assert reloaded2.get_today_flow_points(p1["id"], date_str=today_s) == (None, "")
            assert reloaded2.is_rh_used_today(p1["id"], date_str=today_s) is False
        finally:
            tab.cleanup()
            tab.close()

    print("PASS - Test 9: v1.6.3 Flow daily points, post-wave refresh & RH H3 daily tracking")


def test_10_v167_concurrent_wave_staggering_wait_relay_and_close_guard(app: QApplication):
    """v1.6.7：视频与 GPT 生图同时运行分批启停时自动错开分身、全忙排队接力、关窗防误杀保护与浏览器管理实时占用显示。"""
    import time
    from views.browser_manager_tab import BrowserManagerTabWidget
    from services.browser_launcher import (
        BrowserProfileLeaseManager,
        BrowserWaveScheduler,
        get_browser_lease_manager,
        is_profile_safe_to_close,
    )

    class _FakeMultiServer:
        def __init__(self):
            self.clients = []

        def get_online_clients(self, platform=None):
            if platform:
                return [dict(c) for c in self.clients if c.get("platform") == platform]
            return [dict(c) for c in self.clients]

        def get_client(self, cid):
            return next((c for c in self.clients if c.get("client_id") == cid), None)

    def _pump_until(cond, timeout_s=4.0):
        deadline = time.monotonic() + timeout_s
        while not cond() and time.monotonic() < deadline:
            app.processEvents()
            time.sleep(0.01)
        app.processEvents()

    global_lm = get_browser_lease_manager()
    global_lm.clear_all()
    with tempfile.TemporaryDirectory() as tmp:
        ws = Path(tmp) / "ws_v167"
        ws.mkdir(parents=True, exist_ok=True)
        model = BrowserManagerModel(ws)
        fake_exe = Path(tmp) / "chrome.exe"
        fake_exe.write_bytes(b"MZ")
        profs = []
        for i in range(1, 7):
            profs.append(model.add_profile({
                "name": f"Acc{i}",
                "profile_dir": f"P{i}",
                "browser_kind": "chrome",
                "exe_path": str(fake_exe),
                "user_data_dir": str(ws / f"ud{i}"),
                "email": f"acc{i}@gmail.com",
                "instance_id": f"FC-{i}",
            }))

        srv = _FakeMultiServer()
        video_waves = []
        gpt_waves = []
        closed_log = []
        video_done = []
        gpt_done = []
        gpt_logs = []

        def make_launcher(plat):
            def _launch(p, _url):
                cid = f"{plat}_{p['profile_dir']}"
                srv.clients.append({
                    "client_id": cid,
                    "instance_id": p["instance_id"],
                    "email": p["email"],
                    "platform": plat,
                    "status": "idle",
                    "secondary_tab": False,
                })
                return True, "ok"
            return _launch

        def make_closer(tag):
            def _close(p, _srv, cid):
                closed_log.append((tag, p["profile_dir"], cid))
                srv.clients = [c for c in srv.clients if c.get("client_id") != cid]
                return True, "ok"
            return _close

        mw = type("_MW", (), {"workspace_dir": str(ws), "browser_manager_model": model})()
        bm_tab = BrowserManagerTabWidget(model, srv, mw)
        sched_video = BrowserWaveScheduler(
            model, srv,
            launcher_fn=make_launcher("flow"),
            closer_fn=make_closer("video"),
            lease_manager=global_lm,
            owner_label="🎬 故事视频(Flow)",
        )
        sched_gpt = BrowserWaveScheduler(
            model, srv,
            launcher_fn=make_launcher("chatgpt"),
            closer_fn=make_closer("gpt"),
            lease_manager=global_lm,
            owner_label="🎨 GPT生图",
        )
        sched_video.wave_ready.connect(lambda wi, _tw, _cids, wps: video_waves.append([p["profile_dir"] for p in wps]))
        sched_gpt.wave_ready.connect(lambda wi, _tw, _cids, wps: gpt_waves.append([p["profile_dir"] for p in wps]))
        sched_gpt.log_signal.connect(gpt_logs.append)
        sched_video.all_finished.connect(lambda _ok, _m: video_done.append(True))
        sched_gpt.all_finished.connect(lambda _ok, _m: gpt_done.append(True))

        try:
            # 1) 视频分批先启动 (wave_size=2) -> 拿到 P1, P2
            assert sched_video.start(
                profs, wave_size=2, platform="flow", stagger_sec=0.01,
                connect_timeout_sec=2.0, auto_close_wave=True, cooldown_sec=0.05,
            )
            _pump_until(lambda: len(video_waves) == 1)
            assert video_waves == [["P1", "P2"]], f"Video wave 1 expected P1/P2, got {video_waves}"

            # 2) 视频仍在跑 P1, P2 时，GPT 生图同时用完全相同的 6 个分身池启动 -> 必须自动错开 P1, P2，直接拿 P3, P4！
            assert sched_gpt.start(
                profs, wave_size=2, platform="chatgpt", stagger_sec=0.01,
                connect_timeout_sec=2.0, auto_close_wave=True, cooldown_sec=0.05,
            )
            _pump_until(lambda: len(gpt_waves) == 1)
            assert gpt_waves == [["P3", "P4"]], f"GPT wave 1 must stagger past P1/P2 to P3/P4, got {gpt_waves}"
            assert any("自动错开" in ln for ln in gpt_logs), gpt_logs

            # 3) 浏览器管理页实时显示 4 个分身的占用锁状态
            bm_tab.refresh_table()
            st_p1 = bm_tab.tbl_profiles.item(bm_tab._visible_profile_ids.index(profs[0]["id"]), bm_tab.COL_STATUS).text()
            st_p3 = bm_tab.tbl_profiles.item(bm_tab._visible_profile_ids.index(profs[2]["id"]), bm_tab.COL_STATUS).text()
            st_p5 = bm_tab.tbl_profiles.item(bm_tab._visible_profile_ids.index(profs[4]["id"]), bm_tab.COL_STATUS).text()
            assert "🔒🎬 故事视频(Flow)" in st_p1, st_p1
            assert "🔒🎨 GPT生图" in st_p3, st_p3
            assert "🔒" not in st_p5, st_p5
            assert "🔒占用 4" in bm_tab.lbl_stats.text(), bm_tab.lbl_stats.text()

            # 4) GPT 生图快，先完成 Wave 1 (P3, P4) -> 只关闭 P3, P4（绝不碰 P1, P2），紧接着自动拿 P5, P6！
            sched_gpt.notify_wave_tasks_done(stop_after_close=False)
            _pump_until(lambda: len(gpt_waves) == 2)
            assert gpt_waves == [["P3", "P4"], ["P5", "P6"]], gpt_waves
            gpt_closed_dirs = [d for tag, d, _cid in closed_log if tag == "gpt"]
            assert set(gpt_closed_dirs) == {"P3", "P4"}, closed_log
            assert all(d not in ("P1", "P2") for _tag, d, _cid in closed_log), "Must never close active video browsers!"

            # 5) GPT 继续快速完成 Wave 2 (P5, P6) -> 此时 GPT 剩下的待跑分身只剩 [P1, P2]，而视频还在用 [P1, P2] -> GPT 必须进入 WAITING_LEASE 排队等待，而不是报错退出！
            sched_gpt.notify_wave_tasks_done(stop_after_close=False)
            _pump_until(lambda: sched_gpt.state == BrowserWaveScheduler.WAITING_LEASE)
            assert sched_gpt.state == BrowserWaveScheduler.WAITING_LEASE, sched_gpt.state
            assert not gpt_done, "GPT must wait for leased P1/P2 instead of aborting"

            # 6) 视频终于完成 Wave 1 (P1, P2) -> 关窗冷却释放 P1, P2 -> 视频自动进入 Wave 2 (P3, P4)，同时 GPT 被即时唤醒自动接力拿到 P1, P2！
            sched_video.notify_wave_tasks_done(stop_after_close=False)
            _pump_until(lambda: len(video_waves) == 2 and len(gpt_waves) == 3)
            assert video_waves == [["P1", "P2"], ["P3", "P4"]], video_waves
            assert gpt_waves == [["P3", "P4"], ["P5", "P6"], ["P1", "P2"]], gpt_waves

            # 7) 全部收尾完成 -> 所有占用锁清空
            sched_gpt.notify_wave_tasks_done(stop_after_close=False)
            _pump_until(lambda: len(gpt_done) == 1)
            sched_video.notify_wave_tasks_done(stop_after_close=True)
            _pump_until(lambda: len(video_done) == 1)
            assert global_lm.get_all_leases() == {}, f"All leases must be cleared after finish: {global_lm.get_all_leases()}"

            # 8) 关窗前双重防误杀护栏：即便同一分身上存在其他平台运行中任务或手动占用锁，也绝不发送关窗指令！
            iso_lm = BrowserProfileLeaseManager()
            closed_guard = []
            guard_logs = []
            sched_guard = BrowserWaveScheduler(
                model, srv,
                launcher_fn=make_launcher("chatgpt"),
                closer_fn=lambda p, _s, cid: (closed_guard.append(p["profile_dir"]), (True, "ok"))[1],
                lease_manager=iso_lm,
                owner_label="🎨 GPT生图",
            )
            sched_guard.log_signal.connect(guard_logs.append)
            guard_ready = []
            sched_guard.wave_ready.connect(lambda _wi, _tw, _c, wps: guard_ready.append(wps))
            assert sched_guard.start(
                [profs[0]], wave_size=1, platform="chatgpt", stagger_sec=0.01,
                connect_timeout_sec=2.0, auto_close_wave=True, cooldown_sec=0.05,
            )
            _pump_until(lambda: len(guard_ready) == 1)
            # 模拟同一分身此时出现正在生成中的 Flow 视频任务（即使未走 wave 锁）
            srv.clients.append({
                "client_id": "flow_manual_P1",
                "instance_id": profs[0]["instance_id"],
                "email": profs[0]["email"],
                "platform": "flow",
                "status": "generating",
                "secondary_tab": False,
            })
            safe_now, why_not = is_profile_safe_to_close(
                profs[0], owner_id=sched_guard._owner_id, own_platform="chatgpt",
                plugin_server=srv, model=model, lease_manager=iso_lm,
            )
            assert safe_now is False and "Flow" in why_not, (safe_now, why_not)
            sched_guard.notify_wave_tasks_done(stop_after_close=True)
            _pump_until(lambda: not sched_guard.is_active())
            assert closed_guard == [], f"Close guard must skip closing busy Flow profile P1, got {closed_guard}"
            assert any("保护分身" in ln for ln in guard_logs), guard_logs
        finally:
            sched_video.stop(silent=True)
            sched_gpt.stop(silent=True)
            bm_tab.cleanup()
            bm_tab.close()
            global_lm.clear_all()

    print("PASS - Test 10: v1.6.7 concurrent wave staggering, wait-and-relay, close safety guard & live lease UI")


def test_11_v1610_unified_three_platform_quotas_pills_and_wave_standard(app):
    """v1.6.10: Flow/H3/GPT unified daily quota tracking, colored QuotaPillsDelegate, quota filter & 3-platform wave ordering."""
    import time as _time
    from views.browser_manager_tab import BrowserManagerTabWidget
    from views.table_delegates import QuotaPillsDelegate

    with tempfile.TemporaryDirectory() as tmp:
        ws = Path(tmp) / "ws"
        ws.mkdir(parents=True)
        bm = BrowserManagerModel(ws)
        profs = []
        for idx in range(1, 5):
            profs.append(bm.add_profile({
                "display_name": f"分身{idx}",
                "remark": f"号{idx}",
                "browser_kind": "brave",
                "exe_path": r"C:\Fake\brave.exe",
                "user_data_dir": r"C:\Fake\UD",
                "profile_dir": f"Profile {idx}",
                "instance_id": f"FC-Q{idx}",
                "email": f"q{idx}@example.com",
            }))

        p1, p2, p3, p4 = profs
        today_s = bm.today_str()

        # 1) Untested initial state across all 3 platforms
        q_init = bm.get_today_quota_summary(p1["id"], date_str=today_s)
        assert q_init["flow"]["state"] == "untested"
        assert q_init["rh"]["state"] == "untested"
        assert q_init["gpt"]["state"] == "untested"
        pills_init = QuotaPillsDelegate._build_pill_specs(q_init)
        assert [x["text"] for x in pills_init] == ["F 未检", "H3 未检", "G 未检"]
        assert all(x["dashed"] is True for x in pills_init)
        assert [x["dot"] for x in pills_init] == ["#2563EB", "#7C3AED", "#059669"]

        # 2) Simulate opening & using across Flow / H3 / GPT
        # p1: Flow 0 (exhausted), H3 used, GPT 3/3 exhausted
        bm.record_flow_points(p1, 0, date_str=today_s)
        bm.record_rh_used_today(p1, date_str=today_s)
        bm.record_gpt_used_today(p1, used_count=3, limit=3, date_str=today_s)

        # p2: Flow 1000 (Pro!), H3 available, GPT 2/3 used (1 left)
        bm.record_flow_points(p2, 1000, date_str=today_s)
        bm.record_rh_status_today(p2, "available", date_str=today_s)
        bm.record_gpt_used_today(p2, used_count=2, limit=3, date_str=today_s)

        # p3: Flow untested, H3 untested, GPT checked online (0/3 -> 3 left)
        bm.record_gpt_checked_today(p3, limit=3, date_str=today_s)

        # p4: Flow 45, H3 untested, GPT 18h cooldown
        bm.record_flow_points(p4, 45, date_str=today_s)
        bm.record_gpt_cooldown(p4, _time.time() + 3600, reason="rate_limit")

        # Verify persistence across reload
        bm2 = BrowserManagerModel(ws)
        assert bm2.get_today_rh_status(p1["id"], date_str=today_s)[0] == "used"
        assert bm2.get_today_rh_status(p2["id"], date_str=today_s)[0] == "available"
        assert bm2.get_today_rh_status(p3["id"], date_str=today_s)[0] == "untested"
        assert bm2.get_today_gpt_quota(p1["id"], date_str=today_s)["state"] == "exhausted"
        assert bm2.get_today_gpt_quota(p2["id"], date_str=today_s)["remaining"] == 1
        assert bm2.get_today_gpt_quota(p3["id"], date_str=today_s)["remaining"] == 3
        assert bm2.get_today_gpt_quota(p4["id"], date_str=today_s)["state"] == "cooldown"

        # 3) Distinct color pills per platform & per status
        pills_p1 = QuotaPillsDelegate._build_pill_specs(bm2.get_today_quota_summary(p1["id"], date_str=today_s))
        assert [x["text"] for x in pills_p1] == ["F 0分", "H3 已用", "G 0/3"]
        assert pills_p1[0]["bg"] == "#FEE2E2" and pills_p1[1]["bg"] == "#FFE4E6" and pills_p1[2]["bg"] == "#FEE2E2"

        pills_p2 = QuotaPillsDelegate._build_pill_specs(bm2.get_today_quota_summary(p2["id"], date_str=today_s))
        assert [x["text"] for x in pills_p2] == ["F 1000分", "H3 可用", "G 剩1"]
        assert pills_p2[0]["bg"] == "#2563EB" and pills_p2[0]["fg"] == "#FFFFFF"
        assert pills_p2[1]["bg"] == "#7C3AED" and pills_p2[1]["fg"] == "#FFFFFF"
        assert pills_p2[2]["bg"] == "#FEF3C7" and pills_p2[2]["fg"] == "#78350F"

        pills_p3 = QuotaPillsDelegate._build_pill_specs(bm2.get_today_quota_summary(p3["id"], date_str=today_s))
        assert pills_p3[2]["text"] == "G 剩3" and pills_p3[2]["bg"] == "#059669" and pills_p3[2]["fg"] == "#FFFFFF"

        pills_p4 = QuotaPillsDelegate._build_pill_specs(bm2.get_today_quota_summary(p4["id"], date_str=today_s))
        assert pills_p4[0]["text"] == "F 45分" and pills_p4[0]["bg"] == "#DBEAFE"
        assert pills_p4[2]["text"] == "G 冷却" and pills_p4[2]["bg"] == "#FFEDD5"

        # 3b) Pixel-level anti-brush-leak regression check (v1.6.11):
        # Drawing dot on pill 1/2 must NOT leak solid blue/purple fill onto pill 2/3!
        from PyQt6.QtGui import QImage, QPainter, QStandardItemModel, QStandardItem
        from PyQt6.QtWidgets import QStyleOptionViewItem
        from PyQt6.QtCore import QRect
        img = QImage(214, 32, QImage.Format.Format_ARGB32)
        img.fill(0xFFFFFFFF)
        m_px = QStandardItemModel(1, 1)
        it_px = QStandardItem()
        it_px.setData(
            {
                "flow": {"state": "untested", "points": None},
                "rh": {"state": "untested"},
                "gpt": {"state": "available", "used": 2, "limit": 3, "remaining": 1},
            },
            Qt.ItemDataRole.UserRole,
        )
        m_px.setItem(0, 0, it_px)
        opt_px = QStyleOptionViewItem()
        opt_px.rect = QRect(0, 0, 214, 32)
        dlg_px = QuotaPillsDelegate()
        pt = QPainter(img)
        dlg_px.paint(pt, opt_px, m_px.index(0, 0))
        pt.end()
        # Sample interior corner pixel inside pill 2 (H3 未检 -> #F5F3FF) and pill 3 (G 剩1 -> #FEF3C7)
        c_p2 = img.pixelColor(134, 8)
        c_p3 = img.pixelColor(200, 8)
        assert (c_p2.red(), c_p2.green(), c_p2.blue()) == (0xF5, 0xF3, 0xFF), (
            f"Pill 2 background leaked! got rgb=({c_p2.red()},{c_p2.green()},{c_p2.blue()})"
        )
        assert (c_p3.red(), c_p3.green(), c_p3.blue()) == (0xFE, 0xF3, 0xC7), (
            f"Pill 3 background leaked! got rgb=({c_p3.red()},{c_p3.green()},{c_p3.blue()})"
        )

        # 4) Unified Auto-Wave Scheduling Standard across all 3 platforms (Flow strictly prioritizes free <=50 -> untested -> Pro >50!)
        ordered_fl, skipped_fl = bm2.filter_and_order_flow_profiles_for_wave(bm2.profiles, min_points=10, date_str=today_s)
        assert [p["id"] for p in skipped_fl] == [p1["id"]]
        assert [p["id"] for p in ordered_fl] == [p4["id"], p3["id"], p2["id"]]  # free 45 first, then untested, then Pro 1000 last

        ordered_rh, skipped_rh = bm2.filter_and_order_rh_profiles_for_wave(bm2.profiles, date_str=today_s)
        assert [p["id"] for p in skipped_rh] == [p1["id"]]
        assert [p["id"] for p in ordered_rh] == [p2["id"], p3["id"], p4["id"]]  # confirmed available first, then untested

        ordered_g, skipped_g = bm2.filter_and_order_gpt_profiles_for_wave(bm2.profiles, max_per_account=3, date_str=today_s)
        assert {p["id"] for p in skipped_g} == {p1["id"], p4["id"]}  # exhausted & cooldown skipped
        assert [p["id"] for p in ordered_g] == [p3["id"], p2["id"]]  # least-used available first (0/3 before 2/3)

        # 5) BrowserManagerTabWidget delegate, online check hook, quota filter & per-platform reset
        ps = _MockPluginServer()
        tab = BrowserManagerTabWidget(bm2, ps)
        try:
            assert isinstance(tab.tbl_profiles.itemDelegateForColumn(tab.COL_QUOTA), QuotaPillsDelegate)
            assert tab.tbl_profiles.cellWidget(0, tab.COL_QUOTA) is None

            # Online RH client with free_quota_available=True updates p3 from untested -> available
            tab.on_client_online_or_updated({
                "client_id": "FC-Q3",
                "instance_id": "FC-Q3",
                "platform": "runninghub",
                "free_quota_available": True,
                "secondary_tab": False,
            })
            assert bm2.get_today_rh_status(p3["id"], date_str=today_s)[0] == "available"

            # Quota filter: only GPT usable (should hide p1 exhausted & p4 cooldown -> leave p2 & p3)
            idx_gpt = tab.combo_quota_filter.findData("gpt_usable")
            tab.combo_quota_filter.setCurrentIndex(idx_gpt)
            assert set(tab._visible_profile_ids) == {p2["id"], p3["id"]}

            # Per-platform reset: reset ONLY GPT on p1 -> Flow 0 & H3 used remain intact, GPT returns to untested!
            bm2.clear_today_daily_records([p1["id"]], platform="gpt", date_str=today_s)
            assert bm2.get_today_flow_points(p1["id"], date_str=today_s)[0] == 0
            assert bm2.get_today_rh_status(p1["id"], date_str=today_s)[0] == "used"
            assert bm2.get_today_gpt_quota(p1["id"], date_str=today_s)["state"] == "untested"
        finally:
            tab.cleanup()
            tab.close()

    print("PASS - Test 11: v1.6.10 unified Flow/H3/GPT quotas, colored QuotaPillsDelegate, filter & 3-platform wave standard")


def test_12_rh_not_logged_in_badge_filter_persistence_and_auto_clear(app):
    """RunningHub H3 未登录：跨天持久标注、波次自动跳过、H3 未登录胶囊与筛选、重新登录后自动清除及手动重置。"""
    from views.browser_manager_tab import BrowserManagerTabWidget
    from views.table_delegates import QuotaPillsDelegate
    with tempfile.TemporaryDirectory() as tmp:
        bm = BrowserManagerModel(tmp)
        p_ok = bm.add_profile({"display_name": "RH-OK", "profile_dir": "Profile 1", "instance_id": "FC-RHOK"})
        p_nl = bm.add_profile({"display_name": "RH-NotLogged", "profile_dir": "Profile 2", "instance_id": "FC-RHNL"})
        p_used = bm.add_profile({"display_name": "RH-Used", "profile_dir": "Profile 3", "instance_id": "FC-RHUD"})

        today_s = "2026-12-06"
        tomorrow_s = "2026-12-07"

        bm.record_rh_status_today(p_ok, "available", date_str=today_s)
        bm.record_rh_not_logged_in(p_nl, reason="页面提示「登录后显示价格」", date_str=today_s, now_str="21:30:00")
        bm.record_rh_used_today(p_used, date_str=today_s)

        # Reload from disk & verify cross-day persistence of not_logged_in (unlike daily used!)
        bm2 = BrowserManagerModel(tmp)
        assert bm2.get_today_rh_status(p_nl["id"], date_str=today_s)[0] == "not_logged_in"
        assert bm2.is_rh_not_logged_in(p_nl["id"], date_str=tomorrow_s) is True
        assert bm2.get_today_rh_status(p_used["id"], date_str=tomorrow_s)[0] == "untested"

        # Wave filter skips both used and not_logged_in today; skips not_logged_in tomorrow too!
        ordered_today, skipped_today = bm2.filter_and_order_rh_profiles_for_wave(bm2.profiles, date_str=today_s)
        assert [p["id"] for p in ordered_today] == [p_ok["id"]]
        assert {p["id"] for p in skipped_today} == {p_nl["id"], p_used["id"]}

        ordered_tmrw, skipped_tmrw = bm2.filter_and_order_rh_profiles_for_wave(bm2.profiles, date_str=tomorrow_s)
        assert {p["id"] for p in skipped_tmrw} == {p_nl["id"]}
        assert {p["id"] for p in ordered_tmrw} == {p_ok["id"], p_used["id"]}

        # QuotaPillsDelegate renders distinct crimson "H3 未登录" pill
        qsum_nl = bm2.get_today_quota_summary(p_nl["id"], date_str=today_s)
        assert qsum_nl["rh"]["state"] == "not_logged_in"
        assert "登录后显示价格" in qsum_nl["rh"]["reason"]
        pills_nl = QuotaPillsDelegate._build_pill_specs(qsum_nl)
        assert pills_nl[1]["text"] == "H3 未登录"
        assert pills_nl[1]["bg"] == "#DC2626"

        # BrowserManagerTabWidget filter & live online/login self-healing
        ps = _MockPluginServer()
        tab = BrowserManagerTabWidget(bm2, ps)
        try:
            idx_nl = tab.combo_quota_filter.findData("rh_not_logged_in")
            assert idx_nl >= 0, "BrowserManager must provide 'rh_not_logged_in' filter"
            tab.combo_quota_filter.setCurrentIndex(idx_nl)
            assert tab._visible_profile_ids == [p_nl["id"]]

            idx_rh_ok = tab.combo_quota_filter.findData("rh_usable")
            tab.combo_quota_filter.setCurrentIndex(idx_rh_ok)
            assert p_nl["id"] not in tab._visible_profile_ids

            # Offline status cell shows RH未登录 marker
            tab.combo_quota_filter.setCurrentIndex(0)
            row_nl = tab._visible_profile_ids.index(p_nl["id"])
            assert "未登录" in tab.tbl_profiles.item(row_nl, tab.COL_STATUS).text()

            # Online client reporting logged_in=False marks p_ok as not_logged_in immediately
            tab.on_client_online_or_updated({
                "client_id": "FC-RHOK@rh",
                "instance_id": "FC-RHOK",
                "platform": "runninghub",
                "logged_in": False,
                "login_reason": "侧边栏显示「登录 Runow」",
                "secondary_tab": False,
            })
            assert bm2.is_rh_not_logged_in(p_ok["id"]) is True

            # Online client logging back in (logged_in=True, free_quota_available=True) auto-clears not_logged_in!
            tab.on_client_online_or_updated({
                "client_id": "FC-RHNL@rh",
                "instance_id": "FC-RHNL",
                "platform": "runninghub",
                "logged_in": True,
                "free_quota_available": True,
                "secondary_tab": False,
            })
            assert bm2.is_rh_not_logged_in(p_nl["id"]) is False
            assert bm2.get_today_rh_status(p_nl["id"])[0] == "available"

            # Manual RH reset clears not_logged_in on p_ok
            bm2.clear_today_daily_records([p_ok["id"]], platform="rh")
            assert bm2.is_rh_not_logged_in(p_ok["id"]) is False
        finally:
            tab.cleanup()
            tab.close()

    print("PASS - Test 12: RunningHub H3 not_logged_in persistence, wave skip, crimson pill, filter & auto-clear on login")


def test_13_wave_scheduler_hot_swap_close_and_replace(app: QApplication):
    """BrowserWaveScheduler: mid-wave immediate close + single-slot hot replacement, timeout auto-chain, close guard & exhaustion."""
    from services.browser_launcher import BrowserProfileLeaseManager

    with tempfile.TemporaryDirectory() as tmp:
        ws = Path(tmp) / "ws"
        ws.mkdir(parents=True)
        model = BrowserManagerModel(ws)
        profs = []
        for i in range(1, 6):
            profs.append(model.add_profile({
                "browser_kind": "brave",
                "exe_path": r"C:\Fake\brave.exe",
                "user_data_dir": r"C:\Fake\UD",
                "profile_dir": f"Profile {i}",
                "instance_id": f"FC-HS{i}",
                "email": f"hs{i}@gmail.com",
            }))

        srv = _MockPluginServer()
        leases = BrowserProfileLeaseManager()
        launched = []
        closed = []
        fail_connect_profiles = {"Profile 4"}  # Profile 4 launches but never connects -> must timeout & auto-chain to Profile 5!

        def fake_launch(p, url):
            launched.append(p["profile_dir"])
            if p["profile_dir"] not in fail_connect_profiles:
                srv.clients.append({
                    "client_id": f"cid_{p['profile_dir']}",
                    "instance_id": p["instance_id"],
                    "email": p["email"],
                    "platform": "runninghub",
                    "secondary_tab": False,
                })
            return True, "ok"

        def fake_close(p, _srv, cid):
            closed.append((p["profile_dir"], cid))
            srv.clients = [c for c in srv.clients if c["client_id"] != cid and c.get("instance_id") != p["instance_id"]]
            return True, "closed"

        sched = BrowserWaveScheduler(
            model,
            srv,
            launcher_fn=fake_launch,
            closer_fn=fake_close,
            lease_manager=leases,
            owner_label="🎬 故事视频(RH)",
        )
        ready_waves = []
        rep_ready = []
        rep_exhausted = []
        sched.wave_ready.connect(lambda wi, tw, cids, wps: ready_waves.append((wi, list(cids), [p["profile_dir"] for p in wps])))
        sched.replacement_ready.connect(lambda tag, cid, prof: rep_ready.append((tag, cid, prof["profile_dir"])))
        sched.replacement_exhausted.connect(lambda tag, reason: rep_exhausted.append((tag, reason)))

        # Wave 1 starts Profile 1 and Profile 2 (leaving Profile 3, 4, 5 in pool)
        assert sched.start(
            profs,
            wave_size=2,
            platform="runninghub",
            stagger_sec=0.01,
            connect_timeout_sec=2.0,
            auto_close_wave=True,
            cooldown_sec=0.02,
        )
        for _ in range(40):
            if ready_waves:
                break
            _pump(app, 25)
        assert len(ready_waves) == 1
        assert set(ready_waves[0][1]) == {"cid_Profile 1", "cid_Profile 2"}
        assert leases.get_profile_owners(profs[0]["id"]) and leases.get_profile_owners(profs[1]["id"])

        # 1) Mid-wave immediate replacement of Profile 2 -> closes ONLY Profile 2, keeps Profile 1 open, launches Profile 3!
        res1 = sched.close_and_replace_client("cid_Profile 2", tag="slot_2", reason="生成失败")
        assert res1["closed"] is True and res1["replacing"] is True and res1["exhausted"] is False
        assert ("Profile 2", "cid_Profile 2") in closed
        assert not any(p == "Profile 1" for p, _ in closed), "Healthy sibling Profile 1 must NOT be closed!"
        assert not leases.get_profile_owners(profs[1]["id"]), "Failed Profile 2 lease must be released immediately!"
        assert leases.get_profile_owners(profs[0]["id"]), "Healthy Profile 1 lease must remain active!"
        for _ in range(40):
            if rep_ready:
                break
            _pump(app, 25)
        assert rep_ready == [("slot_2", "cid_Profile 3", "Profile 3")], rep_ready

        # 2) Replace Profile 3 -> Profile 4 times out connecting -> scheduler closes Profile 4 & auto-chains to Profile 5!
        res2 = sched.close_and_replace_client("cid_Profile 3", tag="slot_2b", reason="再次失败")
        assert res2["closed"] is True and res2["replacing"] is True
        # Accelerate Profile 4's launched_at so connect_timeout_sec triggers immediately without sleeping 2s
        for _ in range(20):
            if sched._pending_replacements:
                break
            _pump(app, 20)
        assert sched._pending_replacements and sched._pending_replacements[0]["profile"]["profile_dir"] == "Profile 4"
        sched._pending_replacements[0]["launched_at"] -= 10.0
        sched._poll_replacement_connections()
        for _ in range(40):
            if len(rep_ready) >= 2:
                break
            _pump(app, 25)
        assert any(p == "Profile 4" for p, _ in closed), "Timed-out Profile 4 must be closed!"
        assert rep_ready[-1] == ("slot_2b", "cid_Profile 5", "Profile 5"), rep_ready

        # 3) Pool is now empty -> replacing Profile 5 emits replacement_exhausted cleanly!
        res3 = sched.close_and_replace_client("cid_Profile 5", tag="slot_empty", reason="号池耗尽测试")
        assert res3["closed"] is True and res3["exhausted"] is True
        assert len(rep_exhausted) == 1 and rep_exhausted[0][0] == "slot_empty"

        # 4) Cross-module close protection on Profile 1: another module leases Profile 1 -> close_and_replace skips closing window!
        leases.acquire_profiles([profs[0]["id"]], owner_id="other_gpt_mod", owner_label="🎨 GPT生图", platform="chatgpt")
        closed_before = len(closed)
        res4 = sched.close_and_replace_client("cid_Profile 1", tag="slot_prot", reason="测试保护", request_replacement=False)
        assert res4["closed"] is False
        assert len(closed) == closed_before, "Profile 1 leased by another module must NOT be closed!"

        sched.stop(silent=True)

    print("PASS - Test 13: BrowserWaveScheduler mid-wave close & hot-swap replacement, timeout auto-chain, close guard & exhaustion")


def main():
    app = QApplication.instance() or QApplication(sys.argv)
    test_1_browser_manager_model_scan_lnk_groups_and_memory()
    test_2_wave_scheduler_lifecycle(app)
    test_3_visual_review_dropdown_formatting_and_widths(app)
    test_4_remember_online_dialog_natural_sort_and_hosted_group_selection(app)
    test_5_flow_url_zh_cn_normalization_and_batch_apply(app)
    test_6_shared_brave_matching_autobind_colors_and_dialog(app)
    test_7_no_off_by_one_shift_launch_tag_and_shared_ud_isolation(app)
    test_8_multi_tag_groups_dots_extended_selection_and_page_settings(app)
    test_9_v163_flow_points_and_rh_daily_tracking(app)
    test_10_v167_concurrent_wave_staggering_wait_relay_and_close_guard(app)
    test_11_v1610_unified_three_platform_quotas_pills_and_wave_standard(app)
    test_12_rh_not_logged_in_badge_filter_persistence_and_auto_clear(app)
    test_13_wave_scheduler_hot_swap_close_and_replace(app)
    print("\nALL BROWSER MANAGER, WAVE & VISUAL REVIEW TESTS PASSED.")


if __name__ == "__main__":
    main()
