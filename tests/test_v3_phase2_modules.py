# -*- coding: utf-8 -*-
"""
Comprehensive End-to-End Test Suite for FlowCue v3.0 Phase 2:
  - 📋 Project Management (360P tiered points, head_720p rule, multi-ref images, batch metadata column edit, packed AI jobs, rules)
  - 🌐 Browser Manager (groups, Vids normal/Pro tier, URL memory, cooldown clear)
  - 🌐 Global Hosted Mode (Vids 25/150 deduplicated exact-browser allocation + partial quota no-cooldown,
    Flow 360P knapsack packing, Clear Flow Media strictly excluding Vids, live Flow credit persistence!)
"""
from __future__ import annotations

import asyncio
import json
import os
from pathlib import Path
import socket
import sys
import tempfile
import unittest

from fastapi.testclient import TestClient
import websockets

from models.project_model import ProjectModel


def _find_free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.bind(("127.0.0.1", 0))
        return int(s.getsockname()[1])


class TestFlowCueV3Phase2(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory(prefix="fc_v3_p2_")
        self.root = Path(self._tmp.name)
        self.data_dir = self.root / "appdata"
        self.ws_dir = self.root / "workspace"
        self.cards_dir = self.root / "title_cards"
        self.data_dir.mkdir(parents=True, exist_ok=True)
        self.ws_dir.mkdir(parents=True, exist_ok=True)
        self.cards_dir.mkdir(parents=True, exist_ok=True)

        self.prev_data_env = os.environ.get("FLOWCUE_DATA_DIR")
        os.environ["FLOWCUE_DATA_DIR"] = str(self.data_dir)

        from backend.server import create_app

        self.app = create_app(data_dir=self.data_dir, ws_ports=(), start_gateway=False)
        self.client = TestClient(self.app)
        self.client.__enter__()

        # Point active workspace to temp ws_dir
        self.client.post("/api/projects/workspace", json={"base_path": str(self.ws_dir)})

    def tearDown(self) -> None:
        try:
            self.app.state.ctx.agy_runner.stop_all()
        except Exception:
            pass
        self.client.__exit__(None, None, None)
        if self.prev_data_env is None:
            os.environ.pop("FLOWCUE_DATA_DIR", None)
        else:
            os.environ["FLOWCUE_DATA_DIR"] = self.prev_data_env
        self._tmp.cleanup()

    def test_01_projects_360p_points_multiref_batch_metadata_and_packed_ai(self) -> None:
        qt_loaded = [m for m in sys.modules if m.startswith("PyQt")]
        self.assertEqual(qt_loaded, [])

        # Import 2 projects via TSV
        tsv = (
            "项目名\t外语文案\t标题与备注\t电话卡预设\n"
            "小溪-黑框男-圣经预言\tDios te bendice hoy con gran paz en tu hogar y familia.\t原标题A\t电话卡A\n"
            "苏兰-神父-主来祝福\tAbre tu corazon esta noche porque el milagro llega pronto.\t原标题B\t电话卡B\n"
        )
        r_imp = self.client.post("/api/projects/import", json={"text": tsv, "base_path": str(self.ws_dir)})
        self.assertEqual(r_imp.status_code, 200)
        paths = r_imp.json()["paths"]
        self.assertEqual(len(paths), 2)

        # Populate 5 segments on Project 1 with varying durations (3s, 6s, 10s, 12s, 15s) and sample images
        p1 = Path(paths[0])
        (p1 / "downloads" / "FC0001.jpg").write_bytes(b"\xff\xd8\xff\xd9")
        (p1 / "downloads" / "FC0002.jpg").write_bytes(b"\xff\xd8\xff\xd9")
        pm1 = ProjectModel(p1)
        pm1.spanish_segments = [
            {"text": "Seg one\nwith newline", "duration": 3, "image_name": "FC0001.jpg"},
            {"text": "Seg two", "duration": 6, "image_name": "FC0001.jpg"},
            {"text": "Seg three", "duration": 10, "image_name": "FC0001.jpg"},
            {"text": "Seg four", "duration": 12, "image_name": "FC0001.jpg"},
            {"text": "Seg five", "duration": 15, "image_name": "FC0001.jpg"},
        ]
        pm1.save()

        # Apply head_720p (first 2 segments 720P, remaining 3 segments 360P!)
        r_res = self.client.post(
            "/api/projects/apply-resolution-rule",
            json={"project_paths": [str(p1)], "rule": "head_720p", "head_720p_count": 2},
        )
        self.assertEqual(r_res.status_code, 200)

        det = self.client.get("/api/projects/detail", params={"path": str(p1)}).json()
        segs = det["segments"]
        self.assertEqual(segs[0]["effective_resolution"], "720p")
        self.assertEqual(segs[0]["points"], 9)   # 3s * 3 = 9
        self.assertEqual(segs[1]["effective_resolution"], "720p")
        self.assertEqual(segs[1]["points"], 18)  # 6s * 3 = 18
        self.assertEqual(segs[2]["effective_resolution"], "360p")
        self.assertEqual(segs[2]["points"], 10)  # 360P 10s = 10
        self.assertEqual(segs[3]["effective_resolution"], "360p")
        self.assertEqual(segs[3]["points"], 14)  # 360P 12s = 14
        self.assertEqual(segs[4]["effective_resolution"], "360p")
        self.assertEqual(segs[4]["points"], 20)  # 360P 15s = 20

        # Multi-reference images (素材模式) save & reload
        segs[0]["mode"] = "VIDEO_REFERENCES"
        segs[0]["mode_overridden"] = True
        segs[0]["reference_images"] = ["FC0001.jpg", "FC0002.jpg"]
        r_save = self.client.put("/api/projects/detail", json={"path": str(p1), "fields": {"spanish_segments": segs}})
        self.assertEqual(r_save.status_code, 200)
        det2 = self.client.get("/api/projects/detail", params={"path": str(p1)}).json()
        self.assertEqual(det2["segments"][0]["reference_images"], ["FC0001.jpg", "FC0002.jpg"])

        # Batch Metadata Column Replacement across both projects
        r_bm = self.client.post(
            "/api/projects/batch-metadata",
            json={
                "updates": [
                    {"path": paths[0], "title_brief": "新标题1", "phone_card_name": "新电话卡1"},
                    {"path": paths[1], "title_brief": "新标题2", "phone_card_name": "新电话卡2"},
                ]
            },
        )
        self.assertEqual(r_bm.status_code, 200)
        self.assertEqual(r_bm.json()["updated_count"], 2)
        ov = self.client.get("/api/projects/overview").json()
        by_p = {p["path"]: p for p in ov["projects"]}
        self.assertEqual(by_p[str(Path(paths[0]).resolve())]["title_brief"], "新标题1")
        self.assertEqual(by_p[str(Path(paths[1]).resolve())]["phone_card_name"], "新电话卡2")
        self.assertEqual(by_p[str(Path(paths[0]).resolve())]["template_prefix"], "小溪-黑框男")
        self.assertEqual(by_p[str(Path(paths[1]).resolve())]["template_prefix"], "苏兰-神父")

        # Save inline rules (title_cards_output_dir) & verify packed AI Title Cards + AI Select Presets
        self.client.put("/api/projects/rules", json={"title_cards_output_dir": str(self.cards_dir)})
        # Patch _pump_queue so unit test verifies packed job submission without spawning a real `agy` CLI process
        with unittest.mock.patch.object(self.app.state.ctx.agy_runner, "_pump_queue"):
            r_ai_p = self.client.post("/api/projects/ai-select-presets", json={"project_paths": paths})
            self.assertEqual(r_ai_p.status_code, 200)
            self.assertIn("2个任务打包", r_ai_p.json()["job"]["project_name"])

            r_ai_c = self.client.post("/api/projects/ai-title-cards", json={"project_paths": paths})
            self.assertEqual(r_ai_c.status_code, 200)
            self.assertIn("2张打包", r_ai_c.json()["job"]["project_name"])
            self.assertTrue(r_ai_c.json()["output_date_dir"].startswith(str(self.cards_dir.resolve())))

    def test_02_browser_manager_groups_vids_tier_and_urls(self) -> None:
        # Seed a browser profile directly into bm_model
        bm = self.app.state.ctx.bm_model
        prof = bm.add_profile({
            "display_name": "Profile 1",
            "profile_dir": "Profile 1",
            "user_data_dir": str(self.root / "udata"),
            "exe_path": r"C:\Program Files\Google\Chrome\Application\chrome.exe",
            "email": "acc1@example.com",
        })
        pid = prof["id"]

        for grp in ("Vids分组", "Dola分组", "PixVerse分组", "Muse分组"):
            r_g = self.client.post("/api/browsers/groups/create", json={"name": grp})
            self.assertEqual(r_g.status_code, 200)
            r_add = self.client.post("/api/browsers/profiles/groups", json={"profile_ids": [pid], "group_name": grp, "action": "add"})
            self.assertEqual(r_add.status_code, 200)

        r_tier = self.client.post("/api/browsers/profiles/vids-tier", json={"profile_ids": [pid], "tier": "pro"})
        self.assertEqual(r_tier.status_code, 200)

        r_upd = self.client.put(
            f"/api/browsers/profiles/{pid}",
            json={"vids_url": "https://docs.google.com/videos/d/abc123/edit", "muse_url": "https://muse.ai/"},
        )
        self.assertEqual(r_upd.status_code, 200)

        ov = self.client.get("/api/browsers/overview").json()
        p_out = next(p for p in ov["profiles"] if p["id"] == pid)
        self.assertTrue(p_out["vids_is_pro"])
        self.assertEqual(p_out["vids_limit"], 150)
        self.assertIn("Muse分组", p_out["groups"])
        self.assertIn("Vids分组", p_out["groups"])
        self.assertEqual(p_out["vids_url"], "https://docs.google.com/videos/d/abc123/edit")

    def test_03_hosted_vids_dedup_partial_quota_and_flow_360p_and_clear_isolation(self) -> None:
        # Build 2 projects with 20 + 15 = 35 pending segments (including multiline prompts!)
        p1 = self.ws_dir / "01_Alpha_test-flow"
        p2 = self.ws_dir / "02_Beta_test-flow"
        for p, cnt in ((p1, 20), (p2, 15)):
            (p / "downloads" / "videos").mkdir(parents=True, exist_ok=True)
            (p / "downloads" / "FC0001.jpg").write_bytes(b"\xff\xd8\xff\xd9")
            pm = ProjectModel(p)
            pm.index = 1 if p is p1 else 2
            pm.col1_name = "Alpha" if p is p1 else "Beta"
            pm.selected_resolution = "360p"
            pm.spanish_segments = [
                {"text": f"Line1\nLine2 seg {i}", "duration": 10, "image_name": "FC0001.jpg"}
                for i in range(1, cnt + 1)
            ]
            pm.save()

        # 1. Vids allocation: 35 segments / 25 quota -> EXACTLY 2 batches (25 full + 10 partial), ZERO duplicates!
        r_vids = self.client.post(
            "/api/hosted/allocate",
            json={"project_paths": [str(p1), str(p2)], "engine": "vids", "vids_quota_per_browser": 25},
        )
        self.assertEqual(r_vids.status_code, 200)
        vb = r_vids.json()["batches"]
        self.assertEqual(len(vb), 2)
        self.assertEqual(vb[0]["task_count"], 25)
        self.assertTrue(vb[0]["quota_full"])
        self.assertEqual(vb[1]["task_count"], 10)
        self.assertFalse(vb[1]["quota_full"])  # Partial batch MUST NOT mark monthly cooldown!

        all_uids = [t["task_uid"] for b in vb for t in b["tasks"]]
        self.assertEqual(len(all_uids), 35)
        self.assertEqual(len(set(all_uids)), 35)  # Strict zero duplication!
        # Every task carries single_prompt=True and its own project download_path!
        for b in vb:
            for t in b["tasks"]:
                self.assertTrue(t["single_prompt"])
                self.assertIn(t["project_id"], t["download_path"])

        # 2. Flow allocation with 360P: 10s @ 360P = 10 pts each -> 50pt batch fits EXACTLY 5 tasks per batch -> 7 batches!
        r_flow = self.client.post(
            "/api/hosted/allocate",
            json={"project_paths": [str(p1), str(p2)], "engine": "flow"},
        )
        self.assertEqual(r_flow.status_code, 200)
        fb = r_flow.json()["batches"]
        self.assertEqual(len(fb), 7)
        self.assertTrue(all(b["total_points"] == 50 and b["task_count"] == 5 for b in fb))

        # 3. Live WS test: Clear Flow Media MUST hit Flow client ONLY and NEVER touch Vids client;
        #    AND hosted_batch_finished MUST persist updated Flow points into BrowserManagerModel!
        ws_port = _find_free_port()
        from backend.context import CoreContext

        async def _ws_scenario():
            ctx = CoreContext(data_dir=self.data_dir, ws_ports=(ws_port,))
            ctx.event_bus.bind_loop(asyncio.get_running_loop())
            prof = ctx.bm_model.add_profile({
                "display_name": "FlowAcc",
                "profile_dir": "Default",
                "user_data_dir": str(self.root / "flow_ud"),
                "exe_path": r"C:\Program Files\Google\Chrome\Application\chrome.exe",
                "email": "flowuser@example.com",
                "instance_id": "FC-FL01",
            })
            await ctx.gateway.start()
            try:
                async with websockets.connect(f"ws://127.0.0.1:{ws_port}") as ws_flow, \
                           websockets.connect(f"ws://127.0.0.1:{ws_port}") as ws_vids:
                    await asyncio.wait_for(ws_flow.recv(), timeout=2.0)  # server_hello
                    await asyncio.wait_for(ws_vids.recv(), timeout=2.0)  # server_hello

                    await ws_flow.send(json.dumps({
                        "type": "online", "platform": "flow", "instance_id": "FC-FL01",
                        "email": "flowuser@example.com", "credits": 50, "url": "https://flow.google.com/project/p1",
                    }))
                    await ws_vids.send(json.dumps({
                        "type": "online", "platform": "vids", "instance_id": "FC-VD01",
                        "email": "vidsuser@example.com", "url": "https://docs.google.com/videos/d/v1/edit",
                    }))
                    await asyncio.wait_for(ws_flow.recv(), timeout=2.0)  # server_hello
                    await asyncio.wait_for(ws_vids.recv(), timeout=2.0)  # server_hello

                    # Trigger clear_flow_media_only -> ONLY ws_flow receives it!
                    clr = await ctx.hosted.clear_flow_media_only()
                    self.assertEqual(clr["sent_flow_clients"], 1)
                    flow_msg = json.loads(await asyncio.wait_for(ws_flow.recv(), timeout=2.0))
                    self.assertEqual(flow_msg["action"], "clear_media")
                    with self.assertRaises(asyncio.TimeoutError):
                        await asyncio.wait_for(ws_vids.recv(), timeout=0.25)

                    # Simulate Flow credits drop after batch finish -> persisted into BrowserManagerModel!
                    await ws_flow.send(json.dumps({
                        "type": "hosted_batch_finished",
                        "batch_id": "test_b1",
                        "remaining_points": 20,
                    }))
                    await asyncio.sleep(0.15)
                    updated_p = next(x for x in ctx.bm_model.profiles if x["id"] == prof["id"])
                    self.assertEqual(int(updated_p.get("flow_points_last", -1)), 20)
            finally:
                await ctx.gateway.stop()
                ctx.shutdown()

        asyncio.run(_ws_scenario())


if __name__ == "__main__":
    unittest.main()
