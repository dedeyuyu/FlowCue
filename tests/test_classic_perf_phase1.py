# -*- coding: utf-8 -*-
"""
Unit tests for FlowCue Classic 2.1.47 Phase 1 Performance Optimizations:
  1. GptImageModel: manifest write scoping, stat fast-path, O(1) index, update_tasks_batch, intake cache
  2. BrowserManagerModel: batch_save, deferred save + flush_save, skip _rebuild_indexes on quota updates,
     parse_shortcut_lnks_batch
  3. browser_closer: Win32 GetExtendedTcpTable port map lookup
  4. FFmpegHelper: thread-safe LRU cache on get_media_info() + invalidation on file change
  5. PluginServer: base64 LRU cache in send_tasks_to_client + rate-limited _prune_dead_sockets
"""
from __future__ import annotations

import base64
import io
import json
import os
import sys
import time
from pathlib import Path
from unittest.mock import patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
os.environ.setdefault("FLOWCUE_DISABLE_MCP_BRIDGE", "1")

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from PIL import Image

from models.browser_manager_model import BrowserManagerModel
from models.gpt_image_model import GPT_STAGE_ASSETS, GptImageModel
from services import browser_closer
from services.ffmpeg_helper import FFmpegHelper
from services.plugin_server import PluginServer


def _make_png(path: Path, color=(30, 120, 210), size=(32, 32)) -> Path:
    buf = io.BytesIO()
    Image.new("RGB", size, color).save(buf, format="PNG")
    path.write_bytes(buf.getvalue())
    return path


def test_gpt_image_model_manifest_scoping_stat_fastpath_batch_and_intake_cache(tmp_path: Path):
    ws = tmp_path / "ws"
    root = tmp_path / "projects"
    ws.mkdir()
    root.mkdir()
    m = GptImageModel(ws)
    m.set_projects_root_dir(str(root))
    m.create_project("ProjA")
    m.create_project("ProjB")
    added = m.add_tasks([
        {"name": "A1", "prompt": "asset A1", "project_name": "ProjA", "stage": GPT_STAGE_ASSETS},
        {"name": "A2", "prompt": "asset A2", "project_name": "ProjA", "stage": GPT_STAGE_ASSETS},
        {"name": "B1", "prompt": "asset B1", "project_name": "ProjB", "stage": GPT_STAGE_ASSETS},
    ])
    tid_a1, tid_a2, tid_b1 = added[0]["id"], added[1]["id"], added[2]["id"]

    # 1) O(1) task lookup index
    assert m.get_task_by_id(tid_a1)["name"] == "A1"
    assert m.get_task_by_id(tid_b1)["name"] == "B1"

    # 2) record_account_success / mark_account_anomaly / update_settings write ZERO manifests
    with patch.object(m, "_save_project_slots_manifest", wraps=m._save_project_slots_manifest) as spy_mf:
        m.record_account_success(["acc1", "acc1@test.com"])
        m.mark_account_anomaly(["acc1"], "quota", "limit")
        m.update_settings(wave_size=6)
        assert spy_mf.call_count == 0, f"Expected 0 manifest writes, got {spy_mf.call_count}"

    # 3) set_task_review skips manifest write completely
    with patch.object(m, "_save_project_slots_manifest", wraps=m._save_project_slots_manifest) as spy_mf:
        m.set_task_review(tid_a1, review_status="approved", review_note="looks good")
        assert spy_mf.call_count == 0

    # 4) update_task on slot field writes ONLY ProjA's manifest (NOT ProjB's)
    with patch.object(m, "_save_project_slots_manifest", wraps=m._save_project_slots_manifest) as spy_mf:
        m.update_task(tid_a1, prompt="updated asset A1")
        assert [c.args[0] for c in spy_mf.call_args_list] == ["ProjA"]

    # 5) Stat fast-path skips _compute_disk_digest when file stat is unchanged
    with patch.object(m, "_compute_disk_digest", wraps=m._compute_disk_digest) as spy_dig:
        assert m._reload_if_changed_unlocked() is False
        assert spy_dig.call_count == 0

    # 6) update_tasks_batch does a single save() for multiple tasks
    with patch.object(m, "save", wraps=m.save) as spy_save:
        cnt = m.update_tasks_batch([
            (tid_a1, {"status": "pending", "message": "batch1"}),
            (tid_a2, {"status": "pending", "message": "batch2"}),
        ])
        assert cnt == 2
        assert spy_save.call_count == 1

    # 7) load_project_intake mtime cache hit & invalidation on save_project_intake
    m.save_project_intake("ProjA", {"task_code": "T001"})
    intake_p = m.get_project_intake_path("ProjA")
    with patch.object(Path, "read_text", wraps=intake_p.read_text) as spy_rt:
        d1 = m.load_project_intake("ProjA")
        assert d1["task_code"] == "T001"
        d1["task_code"] = "MUTATED"
        d2 = m.load_project_intake("ProjA")
        assert d2["task_code"] == "T001"  # returned copy protected cache
        assert spy_rt.call_count == 0

    # 8) decode_and_normalize_generated_images pure helper + predecoded_images
    png_file = _make_png(tmp_path / "gen.png")
    b64 = base64.b64encode(png_file.read_bytes()).decode("ascii")
    pre = GptImageModel.decode_and_normalize_generated_images([f"data:image/png;base64,{b64}"])
    assert len(pre[0]) == 1
    saved = m.save_generated_images(tid_a1, [], predecoded_images=pre, expected_project_name="ProjA")
    assert len(saved) == 1 and Path(saved[0]).is_file()


def test_browser_manager_batch_deferred_save_and_lnks(tmp_path: Path):
    bm = BrowserManagerModel(tmp_path)
    p1 = bm.add_profile({
        "exe_path": r"C:\Fake\chrome.exe",
        "user_data_dir": str(tmp_path / "ud"),
        "profile_dir": "Profile 1",
        "display_name": "号1",
        "instance_id": "FC-P1",
        "email": "p1@test.com",
    })

    # 1) batch_save coalesces 50 updates into 1 write
    orig_write = Path.write_text
    writes = []

    def _counting_write(self, *args, **kwargs):
        if self.name.endswith(".browser_manager.json.tmp") or self.name == ".browser_manager.json":
            writes.append(self.name)
        return orig_write(self, *args, **kwargs)

    with patch.object(Path, "write_text", _counting_write):
        with bm.batch_save(rebuild_indexes=False):
            for i in range(50):
                bm.record_flow_points(p1, 100 + i)
    assert len(writes) == 1, f"Expected 1 coalesced write, got {len(writes)}"

    # 2) record_flow_points skips _rebuild_indexes and deferred save flushes cleanly
    with patch.object(bm, "_rebuild_indexes", wraps=bm._rebuild_indexes) as spy_idx:
        bm.record_flow_points(p1, 777, deferred=True)
        assert bm.flush_save() is True
        assert spy_idx.call_count == 0
    bm2 = BrowserManagerModel(tmp_path)
    assert bm2.get_today_flow_points(p1)[0] == 777

    # 3) parse_shortcut_lnks_batch handles missing files cleanly
    res = BrowserManagerModel.parse_shortcut_lnks_batch([str(tmp_path / "missing1.lnk"), str(tmp_path / "missing2.lnk")])
    assert all(v is None for v in res.values())


def test_browser_closer_win32_tcp_table():
    pmap = browser_closer._refresh_port_map()
    assert isinstance(pmap, dict)
    if os.name == "nt":
        win_map = browser_closer._refresh_port_map_win32()
        assert isinstance(win_map, dict)
        assert len(win_map) > 0, "Expected at least one active TCP socket from GetExtendedTcpTable"


def test_ffmpeg_helper_get_media_info_lru_cache(tmp_path: Path):
    FFmpegHelper.clear_media_info_cache()
    f = tmp_path / "clip.mp4"
    f.write_bytes(b"fake-video-1")

    fake_json = json.dumps({
        "format": {"duration": "7.25"},
        "streams": [{"codec_type": "video", "width": 720, "height": 1280, "r_frame_rate": "30/1"}],
    }).encode("utf-8")

    class _FakeRes:
        returncode = 0
        stdout = fake_json
        stderr = b""

    with patch("services.ffmpeg_helper.subprocess.run", return_value=_FakeRes()) as spy_run:
        i1 = FFmpegHelper.get_media_info(f)
        i2 = FFmpegHelper.get_media_info(f)
        assert i1["duration"] == 7.25 and i2["duration"] == 7.25
        assert spy_run.call_count == 1, f"Expected LRU cache hit (1 call), got {spy_run.call_count}"

        # Modifying file size invalidates cache
        f.write_bytes(b"fake-video-222222")
        FFmpegHelper.get_media_info(f)
        assert spy_run.call_count == 2


def test_plugin_server_b64_cache_and_rate_limited_prune(tmp_path: Path):
    ps = PluginServer(port=0)
    img_p = _make_png(tmp_path / "ref.png")

    class _DummySock:
        def __init__(self):
            self.sent = []

        def sendTextMessage(self, text: str):
            self.sent.append(json.loads(text))

    sock = _DummySock()
    ps.clients = {sock: {"client_id": "FC-T1", "platform": "flow", "status": "idle"}}

    # Rate-limited prune
    with patch.object(ps, "_prune_dead_sockets", return_value=0) as spy_prune:
        for _ in range(5):
            ps.get_online_clients()
        assert spy_prune.call_count == 1

    # Base64 cache reuse across repeated tasks referencing same image
    tasks = [
        {"prompt": "t1", "local_image_path": str(img_p)},
        {"prompt": "t2", "local_image_path": str(img_p)},
    ]
    assert ps.send_tasks_to_client("FC-T1", "b1", tasks) is True
    assert len(ps._img_b64_cache) == 1
    assert len(sock.sent) == 1
    assert sock.sent[0]["tasks"][0]["image_data_url"].startswith("data:image/png;base64,")
    assert sock.sent[0]["tasks"][0]["image_data_url"] == sock.sent[0]["tasks"][1]["image_data_url"]
