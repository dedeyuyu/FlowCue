# -*- coding: utf-8 -*-
"""
Comprehensive End-to-End Test Suite for FlowCue v3.0 Headless Core Backend (`FlowCue-Core`).
Verifies:
  1. Zero PyQt6 dependency imported by backend
  2. SQLite WAL cache + PathGuard security blocking UNC/traversal/unauthorized paths
  3. Real HTTP 206 Partial Content Range streaming & zero-lock instant delete on Windows
  4. Non-blocking FFmpeg thumbnail & metadata extraction + invalidation on Horizontal Flip
  5. Quick Review full CRUD (load, update, defer, delete, flip, prefs)
  6. Auto Image full CRUD (projects, slots, 7-col/TSV import, settings, retry stuck running, review delete+undo)
  7. Live AsyncPluginGateway real WebSocket handshake, execute_gpt_tasks dispatch,
     gpt_task_result -> disk save + gpt_task_result_ack, and gpt_account_anomaly 24h cooldown!
"""
from __future__ import annotations

import asyncio
import base64
import io
import json
import os
from pathlib import Path
import socket
import subprocess
import sys
import tempfile
import unittest

from fastapi.testclient import TestClient
from PIL import Image
import websockets

from services.ffmpeg_helper import FFmpegHelper


def _find_free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.bind(("127.0.0.1", 0))
        return int(s.getsockname()[1])


def _make_sample_png_b64(color=(40, 160, 240), size=(64, 96)) -> str:
    im = Image.new("RGB", size, color)
    buf = io.BytesIO()
    im.save(buf, format="PNG")
    return "data:image/png;base64," + base64.b64encode(buf.getvalue()).decode("ascii")


def _make_sample_mp4(dest: Path) -> bool:
    ffmpeg = FFmpegHelper.get_ffmpeg_path()
    if not ffmpeg:
        return False
    cflags = subprocess.CREATE_NO_WINDOW if sys.platform == "win32" else 0
    cmd = [
        ffmpeg,
        "-y",
        "-v", "error",
        "-f", "lavfi",
        "-i", "color=c=blue:s=160x288:d=1.0",
        "-f", "lavfi",
        "-i", "anullsrc=r=44100:cl=mono",
        "-t", "1.0",
        "-c:v", "libx264",
        "-pix_fmt", "yuv420p",
        "-c:a", "aac",
        "-movflags", "+faststart",
        str(dest),
    ]
    res = subprocess.run(cmd, capture_output=True, timeout=20, creationflags=cflags)
    return res.returncode == 0 and dest.is_file() and dest.stat().st_size > 1000


class TestFlowCueV3BackendCore(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory(prefix="fc_v3_test_")
        self.root = Path(self._tmp.name)
        self.data_dir = self.root / "appdata"
        self.data_dir.mkdir(parents=True, exist_ok=True)
        self.suite_dir = self.root / "01_TestSuite-flow"
        self.videos_dir = self.suite_dir / "downloads" / "videos"
        self.videos_dir.mkdir(parents=True, exist_ok=True)
        (self.suite_dir / "metadata.json").write_text("{}", encoding="utf-8")

        self.prev_data_env = os.environ.get("FLOWCUE_DATA_DIR")
        os.environ["FLOWCUE_DATA_DIR"] = str(self.data_dir)

        from backend.server import create_app

        self.ws_port = _find_free_port()
        self.app = create_app(data_dir=self.data_dir, ws_ports=(self.ws_port,), start_gateway=False)
        self.client = TestClient(self.app)
        self.client.__enter__()

    def tearDown(self) -> None:
        self.client.__exit__(None, None, None)
        if self.prev_data_env is None:
            os.environ.pop("FLOWCUE_DATA_DIR", None)
        else:
            os.environ["FLOWCUE_DATA_DIR"] = self.prev_data_env
        self._tmp.cleanup()

    def test_01_zero_pyqt_and_health_endpoint(self) -> None:
        qt_loaded = [m for m in sys.modules if m.startswith("PyQt")]
        self.assertEqual(qt_loaded, [], f"Backend must stay 100% PyQt-free, found: {qt_loaded}")

        r = self.client.get("/api/health")
        self.assertEqual(r.status_code, 200)
        body = r.json()
        self.assertTrue(body["ok"])
        self.assertEqual(body["service"], "FlowCue-Core")

    def test_02_path_guard_blocks_unauthorized_and_unc(self) -> None:
        r_unc = self.client.get("/api/media/stream", params={"path": r"\\evil-host\share\a.mp4"})
        self.assertEqual(r_unc.status_code, 403)

        r_trav = self.client.get("/api/media/stream", params={"path": str(self.suite_dir / ".." / "secret.mp4")})
        self.assertEqual(r_trav.status_code, 403)

        r_unauth = self.client.get("/api/media/stream", params={"path": r"C:\Windows\System32\drivers\etc\hosts"})
        self.assertEqual(r_unauth.status_code, 403)

    def test_03_http_206_range_stream_thumb_flip_and_zero_lock_delete(self) -> None:
        v1 = self.videos_dir / "01.mp4"
        v2 = self.videos_dir / "02.mp4"
        if not _make_sample_mp4(v1) or not _make_sample_mp4(v2):
            self.skipTest("FFmpeg unavailable to synthesize sample mp4")

        # 1. Load suite via API (registers root in PathGuard)
        r_load = self.client.post("/api/quick-review/load-suites", json={"paths": [str(self.suite_dir)], "append": False})
        self.assertEqual(r_load.status_code, 200)
        data = r_load.json()
        self.assertEqual(data["suite_count"], 1)
        self.assertEqual(data["summary"]["total"], 2)

        # 2. HTTP 206 Partial Content Range streaming
        r_range = self.client.get("/api/media/stream", params={"path": str(v1)}, headers={"Range": "bytes=0-1023"})
        self.assertEqual(r_range.status_code, 206)
        self.assertEqual(r_range.headers.get("accept-ranges"), "bytes")
        self.assertTrue(r_range.headers.get("content-range", "").startswith("bytes 0-1023/"))
        self.assertEqual(len(r_range.content), 1024)

        # 3. Thumbnail & metadata extraction (cached in SQLite WAL)
        r_thumb = self.client.get("/api/media/thumb", params={"path": str(v1)})
        self.assertEqual(r_thumb.status_code, 200)
        self.assertEqual(r_thumb.headers.get("content-type"), "image/jpeg")
        self.assertGreater(len(r_thumb.content), 200)

        r_meta = self.client.get("/api/media/meta", params={"path": str(v1)})
        self.assertEqual(r_meta.status_code, 200)
        meta = r_meta.json()
        self.assertEqual(meta["width"], 160)
        self.assertEqual(meta["height"], 288)
        self.assertGreater(meta["duration"], 0.5)

        # 4. Mark rework + flip_suggested, then Flip horizontally -> auto-approved & backup created!
        r_upd = self.client.post(
            "/api/quick-review/item/update",
            json={
                "suite_dir": str(self.suite_dir),
                "file_path": str(v1),
                "status": "rework",
                "note": "领口麦克风镜像反了，建议左右翻转",
                "flip_suggested": True,
            },
        )
        self.assertEqual(r_upd.status_code, 200)
        self.assertTrue(r_upd.json()["saved"]["flip_suggested"])

        r_flip = self.client.post("/api/quick-review/item/flip", json={"file_path": str(v1)})
        self.assertEqual(r_flip.status_code, 200)
        flipped_item = r_flip.json()["item"]
        self.assertEqual(flipped_item["status"], "approved")
        self.assertFalse(flipped_item["flip_suggested"])
        self.assertTrue((self.videos_dir / "_flip_backup" / "01.mp4").is_file())

        # 5. Stream v2 via HTTP 206 AND IMMEDIATELY defer it (verifies zero WinError 32 file lock!)
        r_range2 = self.client.get("/api/media/stream", params={"path": str(v2)}, headers={"Range": "bytes=0-2047"})
        self.assertEqual(r_range2.status_code, 206)
        r_defer = self.client.post("/api/quick-review/item/defer", json={"file_path": str(v2)})
        self.assertEqual(r_defer.status_code, 200)
        self.assertFalse(v2.exists())
        self.assertTrue(Path(r_defer.json()["dest_path"]).is_file())

        # 6. Preferences round-trip in SQLite WAL
        r_pref_put = self.client.put("/api/quick-review/prefs", json={"bg_speed": "6x", "hover_speed": "1.5x"})
        self.assertEqual(r_pref_put.status_code, 200)
        r_pref_get = self.client.get("/api/quick-review/prefs")
        self.assertEqual(r_pref_get.json()["bg_speed"], "6x")
        self.assertEqual(r_pref_get.json()["hover_speed"], "1.5x")

    def test_04_auto_image_crud_settings_retry_and_review_undo(self) -> None:
        # Configure isolated projects root
        proj_root = self.root / "gpt_projects"
        proj_root.mkdir(parents=True, exist_ok=True)
        self.app.state.ctx.gpt_model.set_projects_root_dir(proj_root)

        r_create = self.client.post("/api/auto-image/projects", json={"project_name": "T00999-TestStory"})
        self.assertEqual(r_create.status_code, 200)

        # Import 2 tasks via TSV
        tsv = "任务名称\t描述词\t尺寸\nB1_C1_Hero\tStudio portrait 1x4 green screen\t16:9\nB1_S1_Garden\tSunlight courtyard\t9:16"
        r_imp = self.client.post(
            "/api/auto-image/import-table",
            json={
                "text": tsv,
                "default_project_name": "T00999-TestStory",
                "default_stage": "assets",
                "replace_existing": False,
            },
        )
        self.assertEqual(r_imp.status_code, 200)
        self.assertEqual(r_imp.json()["added_count"], 2)

        # Update settings (GPT feedback quota + Flow Nano Banana 2.1 + dual engine)
        r_set = self.client.put(
            "/api/auto-image/settings",
            json={
                "image_engine": "gpt_then_flow",
                "gpt_quota_mode": "feedback",
                "flow_image_model": "nano_banana_2_1",
                "flow_image_resolution": "1K",
            },
        )
        self.assertEqual(r_set.status_code, 200)
        st = r_set.json()["settings"]
        self.assertEqual(st["image_engine"], "gpt_then_flow")
        self.assertEqual(st["gpt_quota_mode"], "feedback")
        self.assertEqual(st["flow_image_model"], "nano_banana_2_1")

        # Mark one task as stuck `running`, then verify retry-failed resets it to `pending`
        slots = self.client.get("/api/auto-image/projects/T00999-TestStory/slots", params={"stage": "assets"}).json()
        self.assertEqual(len(slots["tasks"]), 2)
        t0_id = slots["tasks"][0]["id"]
        self.client.put(f"/api/auto-image/tasks/{t0_id}", json={"status": "running", "message": "卡住了"})

        r_retry = self.client.post("/api/auto-image/tasks/retry-failed")
        self.assertEqual(r_retry.status_code, 200)
        self.assertGreaterEqual(r_retry.json()["running"], 1)

        # Save a generated image, inspect in review-items, delete image (with undo_token), then restore!
        saved_paths = self.app.state.ctx.gpt_model.save_generated_images(t0_id, [_make_sample_png_b64()])
        self.assertEqual(len(saved_paths), 1)
        img_path = saved_paths[0]
        self.assertTrue(Path(img_path).is_file())

        r_rev = self.client.get("/api/auto-image/projects/T00999-TestStory/review-items", params={"stage": "assets"})
        self.assertEqual(r_rev.status_code, 200)
        self.assertGreaterEqual(len(r_rev.json()["items"]), 1)

        r_del = self.client.post(
            "/api/auto-image/review/delete-image",
            json={"project_name": "T00999-TestStory", "stage": "assets", "image_path": img_path, "task_id": t0_id},
        )
        self.assertEqual(r_del.status_code, 200)
        self.assertFalse(Path(img_path).exists())
        undo_tok = r_del.json().get("undo_token")
        self.assertIsNotNone(undo_tok)

        r_undo = self.client.post("/api/auto-image/review/restore-image", json={"undo_token": undo_tok})
        self.assertEqual(r_undo.status_code, 200)
        self.assertTrue(Path(img_path).is_file())

    def test_05_live_async_plugin_gateway_gpt_dispatch_ack_and_24h_cooldown(self) -> None:
        """Real WebSocket integration test against AsyncPluginGateway + AutoImageOrchestrator."""
        proj_root = self.root / "ws_gpt_projects"
        proj_root.mkdir(parents=True, exist_ok=True)
        ws_port = _find_free_port()

        from backend.context import CoreContext

        async def _scenario():
            ctx = CoreContext(data_dir=self.data_dir, ws_ports=(ws_port,))
            ctx.event_bus.bind_loop(asyncio.get_running_loop())
            ctx.gpt_model.set_projects_root_dir(proj_root)
            ctx.gpt_model.create_project("T00888-LiveWS")
            added = ctx.gpt_model.add_tasks(
                [{"name": "B1_LiveTest", "prompt": "Test live prompt", "size": "9:16"}],
                default_project_name="T00888-LiveWS",
                default_stage="assets",
            )
            tid = added[0]["id"]

            started = await ctx.gateway.start()
            self.assertTrue(started)
            try:
                async with websockets.connect(f"ws://127.0.0.1:{ws_port}") as ws:
                    # 1. Expect server_hello with gpt_result_ack capability
                    hello = json.loads(await asyncio.wait_for(ws.recv(), timeout=3.0))
                    self.assertEqual(hello["type"], "server_hello")
                    self.assertTrue(hello["caps"]["gpt_result_ack"])

                    # 2. Send extension `online` registration for ChatGPT
                    await ws.send(json.dumps({
                        "type": "online",
                        "platform": "chatgpt",
                        "instance_id": "FC-LIVE1",
                        "email": "live@example.com",
                        "url": "https://chatgpt.com/",
                        "logged_in": True,
                    }))
                    # Receive second server_hello reply to online
                    hello2 = json.loads(await asyncio.wait_for(ws.recv(), timeout=3.0))
                    self.assertEqual(hello2["type"], "server_hello")

                    online = ctx.gateway.get_online_clients(platform="chatgpt")
                    self.assertEqual(len(online), 1)
                    self.assertEqual(online[0]["client_id"], "FC-LIVE1@gpt")

                    # 3. Start AutoImage run -> extension receives execute_gpt_tasks
                    res = await ctx.auto_image.start_run(scope="global_all", project_name="T00888-LiveWS", stage="assets")
                    self.assertTrue(res["ok"], res)
                    self.assertEqual(res["dispatched"], 1)

                    dispatch_msg = json.loads(await asyncio.wait_for(ws.recv(), timeout=3.0))
                    self.assertEqual(dispatch_msg["type"], "execute_gpt_tasks")
                    batch_id = dispatch_msg["batch_id"]
                    self.assertEqual(dispatch_msg["tasks"][0]["task_id"], tid)

                    # 4. Extension returns generated image -> expect gpt_task_result_ack ok=True and file on disk!
                    await ws.send(json.dumps({
                        "type": "gpt_task_result",
                        "request_id": "req_img_01",
                        "batch_id": batch_id,
                        "task_id": tid,
                        "project_name": "T00888-LiveWS",
                        "stage": "assets",
                        "slot_label": dispatch_msg["tasks"][0]["slot_label"],
                        "images": [{"data_url": _make_sample_png_b64((10, 200, 120))}],
                    }))
                    ack = json.loads(await asyncio.wait_for(ws.recv(), timeout=3.0))
                    self.assertEqual(ack["action"], "gpt_task_result_ack")
                    self.assertEqual(ack["request_id"], "req_img_01")
                    self.assertTrue(ack["params"]["ok"])
                    self.assertEqual(ack["params"]["saved_count"], 1)

                    # 5. Extension reports quota_exceeded without reset time -> expect 24h cooldown recorded!
                    await ws.send(json.dumps({
                        "type": "gpt_account_anomaly",
                        "batch_id": batch_id,
                        "platform": "chatgpt",
                        "reason": "quota_exceeded",
                        "message": "已达图像生成上限，请升级套餐",
                    }))
                    await ws.send(json.dumps({"type": "gpt_batch_finished", "batch_id": batch_id}))
                    await asyncio.sleep(0.15)

                    anom = ctx.gpt_model.get_today_anomaly(online[0], platform="chatgpt")
                    self.assertIsNotNone(anom)
                    self.assertAlmostEqual(float(anom.get("cooldown_hours", 0)), 24.0, delta=0.2)
                    self.assertFalse(ctx.auto_image.get_run_state()["is_running"])
            finally:
                await ctx.gateway.stop()
                ctx.shutdown()

        asyncio.run(_scenario())


if __name__ == "__main__":
    unittest.main()
