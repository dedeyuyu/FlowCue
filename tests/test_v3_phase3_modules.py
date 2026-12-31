# -*- coding: utf-8 -*-
"""
Comprehensive Phase 3 end-to-end tests for FlowCue v3.0:
  - Zero PyQt6 across all 12 routers
  - 🎬 故事视频: scan, detail, segment edit, review+archive to 返修/, packed Muse AI submission
  - 🎞️ 批量 Reels: external video + .srt import, custom subtitle presets, pure-software auto-equip
    (duplicate sequence Title Cards Name / Name 2 + flat Phone Card 30s), real FFmpeg card-overlay export
  - 📖 创作图鉴: root, CRUD, pin
  - 🎵 音乐库与配乐: BGM tasks CRUD + local audio import/favorite/delete
  - 🎬 制作合成: scan folder + real FFmpeg concat merge
  - 🚀 批量生成: CRUD + single_prompt=True enforcement (newlines never split tasks)
  - ⚡ Colab 算力: node upsert/list/settings/delete
"""
from __future__ import annotations

import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

from fastapi.testclient import TestClient

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from services.ffmpeg_helper import FFmpegHelper

_SUBPROCESS_FLAGS = subprocess.CREATE_NO_WINDOW if sys.platform == "win32" else 0


def _make_tiny_mp4(path: Path, duration: float = 1.5, color: str = "blue") -> None:
    ff = FFmpegHelper.get_ffmpeg_path()
    assert ff, "FFmpeg is required for Phase 3 media tests"
    path.parent.mkdir(parents=True, exist_ok=True)
    cmd = [
        ff, "-y", "-v", "error",
        "-f", "lavfi", "-i", f"color=c={color}:s=180x320:d={duration}:r=15",
        "-f", "lavfi", "-i", f"sine=frequency=440:duration={duration}",
        "-c:v", "libx264", "-preset", "ultrafast", "-pix_fmt", "yuv420p",
        "-c:a", "aac", "-shortest", str(path),
    ]
    r = subprocess.run(cmd, capture_output=True, text=True, timeout=30, creationflags=_SUBPROCESS_FLAGS)
    assert r.returncode == 0 and path.is_file(), f"ffmpeg failed: {r.stderr}"


def _make_tiny_png(path: Path, rgba: tuple[int, int, int, int] = (255, 64, 64, 180)) -> None:
    from PIL import Image
    path.parent.mkdir(parents=True, exist_ok=True)
    img = Image.new("RGBA", (180, 320), rgba)
    img.save(path)


def _make_tiny_wav(path: Path, duration: float = 1.0) -> None:
    ff = FFmpegHelper.get_ffmpeg_path()
    assert ff
    path.parent.mkdir(parents=True, exist_ok=True)
    cmd = [
        ff, "-y", "-v", "error",
        "-f", "lavfi", "-i", f"sine=frequency=330:duration={duration}",
        str(path),
    ]
    r = subprocess.run(cmd, capture_output=True, text=True, timeout=20, creationflags=_SUBPROCESS_FLAGS)
    assert r.returncode == 0 and path.is_file(), f"wav ffmpeg failed: {r.stderr}"


class TestPhase3Modules(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory(prefix="fc_v3_p3_")
        self.root = Path(self._tmp.name).resolve()
        self.data_dir = self.root / "appdata"
        self.data_dir.mkdir(parents=True, exist_ok=True)

        from backend.server import create_app
        self.app = create_app(data_dir=self.data_dir, start_gateway=False)
        self.client = TestClient(self.app)
        self.client.__enter__()

    def tearDown(self) -> None:
        self.client.__exit__(None, None, None)
        self._tmp.cleanup()

    def test_01_zero_pyqt_and_all_phase3_overviews(self) -> None:
        qt_mods = [m for m in sys.modules if "PyQt" in m]
        self.assertEqual(qt_mods, [], f"Unexpected PyQt imports: {qt_mods}")
        for ep in (
            "/api/story/overview",
            "/api/reels/overview",
            "/api/atlas/overview",
            "/api/music/overview",
            "/api/batch/overview",
            "/api/colab/overview",
        ):
            r = self.client.get(ep)
            self.assertEqual(r.status_code, 200, f"{ep} -> {r.text}")

    def test_02_story_video_crud_review_and_packed_muse_submit(self) -> None:
        story_root = self.root / "story_root"
        p1 = story_root / "T001-测试故事A"
        p2 = story_root / "T002-测试故事B"
        for p in (p1, p2):
            seg_dir = p / "EP01_SC01_SEG01_0-10s_10s_开场"
            seg_dir.mkdir(parents=True, exist_ok=True)
            (seg_dir / "EP01_SC01_SEG01_10s_prompt.txt").write_text("测试分镜提示词", encoding="utf-8")
            _make_tiny_png(seg_dir / "@image1_hero.png")
            _make_tiny_mp4(p / "videos" / "01_开场.mp4", duration=1.2)

        r_root = self.client.post("/api/story/root", json={"story_root_dir": str(story_root)})
        self.assertEqual(r_root.status_code, 200)

        ov = self.client.get("/api/story/overview").json()
        self.assertEqual(len(ov["projects"]), 2)

        det = self.client.get("/api/story/detail", params={"path": str(p1)}).json()
        self.assertEqual(len(det["segments"]), 1)
        seg = det["segments"][0]
        self.assertEqual(len(seg["images"]), 1)
        self.assertTrue(seg["completed"])

        # Edit prompt & engine
        r_save = self.client.put("/api/story/segment", json={
            "project_dir": str(p1),
            "segment_dir": seg["dir"],
            "segment_name": seg["name"],
            "prompt": "修改后的高精提示词",
            "platform": "muse",
            "duration": 15,
        })
        self.assertEqual(r_save.status_code, 200)
        det2 = self.client.get("/api/story/detail", params={"path": str(p1)}).json()
        self.assertIn("修改后的高精提示词", det2["segments"][0]["prompt"])

        # Review & archive to 返修/
        r_rev = self.client.post("/api/story/review", json={
            "project_dir": str(p1),
            "segment_name": seg["name"],
            "status": "rework",
            "note": "第 1s 手部穿帮",
            "archive_video": True,
            "video_path": seg["video_path"],
        })
        self.assertEqual(r_rev.status_code, 200)
        archived = r_rev.json()["archived_path"]
        self.assertTrue(archived and os.path.isfile(archived))
        self.assertIn("返修", archived)

        # Packed Muse Submit: 2 checked projects -> 1 single AI job!
        fake_job = {"job_id": "job_muse_packed_1", "status": "queued"}
        with patch.object(self.app.state.ctx.agy_runner, "submit_stage", return_value=fake_job) as mock_sub:
            r_sub = self.client.post("/api/story/muse/submit", json={
                "project_dirs": [str(p1), str(p2)],
                "sheet_url": "https://docs.google.com/spreadsheets/d/test/edit",
            })
            self.assertEqual(r_sub.status_code, 200)
            self.assertEqual(mock_sub.call_count, 1)
            call_ctx = mock_sub.call_args.kwargs.get("context") or {}
            self.assertEqual(len(call_ctx.get("project_dirs") or []), 2)

    def test_03_batch_reels_external_srt_auto_equip_and_ffmpeg_export(self) -> None:
        # Prepare cards dirs (dated Title Cards with duplicate #1 and #2, flat Phone Card)
        title_dir = self.root / "cards" / "title"
        day_dir = title_dir / "2026-12-23"
        phone_dir = self.root / "cards" / "phone"
        _make_tiny_png(day_dir / "小溪-黑框男.png", (255, 0, 0, 160))
        _make_tiny_png(day_dir / "小溪-黑框男 2.png", (0, 255, 0, 160))
        _make_tiny_png(phone_dir / "小溪-黑框男.png", (0, 0, 255, 160))

        cm = self.app.state.ctx.config_manager
        cm.load()
        cm.reels_title_cards_dir = str(title_dir)
        cm.reels_phone_cards_dir = str(phone_dir)
        cm.save()

        # Add matching custom subtitle preset
        r_pr = self.client.post("/api/reels/presets", json={"name": "小溪-黑框男", "action": "add"})
        self.assertEqual(r_pr.status_code, 200)
        self.assertIn("小溪-黑框男", r_pr.json()["subtitle_presets"])

        # Prepare 2 external videos + sibling .srt
        ext_dir = self.root / "external_videos"
        v1 = ext_dir / "01_小溪-黑框男-第一条测试.mp4"
        v2 = ext_dir / "02_小溪-黑框男-第二条测试.mp4"
        _make_tiny_mp4(v1, duration=2.0, color="navy")
        _make_tiny_mp4(v2, duration=2.0, color="darkgreen")
        v1.with_suffix(".srt").write_text(
            "1\n00:00:00,000 --> 00:00:01,000\nHola amigos bendiciones\n\n"
            "2\n00:00:01,100 --> 00:00:02,000\nSegunda linea de prueba\n",
            encoding="utf-8",
        )

        r_imp = self.client.post("/api/reels/import", json={"paths": [str(v1), str(v2)], "from_workspace": False})
        self.assertEqual(r_imp.status_code, 200)
        self.assertEqual(r_imp.json()["added_count"], 2)
        t1, t2 = r_imp.json()["tasks"][0], r_imp.json()["tasks"][1]
        self.assertEqual(t1["source_type"], "external")
        self.assertEqual(len(t1["srt_segments"]), 2)

        # Pure-software Auto-Equip (phone_card_start_sec=1.0 so 2s test video triggers phone card too!)
        r_eq = self.client.post("/api/reels/auto-equip", json={
            "date_str": "2026-12-23",
            "phone_card_start_sec": 1.0,
        })
        self.assertEqual(r_eq.status_code, 200)
        eq = r_eq.json()
        self.assertEqual(eq["matched_sub"], 2)
        self.assertEqual(eq["matched_title"], 2)
        self.assertEqual(eq["matched_phone"], 2)
        tasks_after = eq["tasks"]
        self.assertEqual(tasks_after[0]["subtitle_preset"], "小溪-黑框男")
        self.assertNotEqual(tasks_after[0]["title_card_path"], tasks_after[1]["title_card_path"])
        self.assertTrue(tasks_after[1]["title_card_path"].endswith("小溪-黑框男 2.png"))
        self.assertEqual(tasks_after[0]["phone_card_path"], tasks_after[1]["phone_card_path"])

        # Real FFmpeg export of first task with both PNG card overlays!
        r_exp = self.client.post("/api/reels/export", json={"task_ids": [tasks_after[0]["id"]]})
        self.assertEqual(r_exp.status_code, 200, r_exp.text)
        exp_data = r_exp.json()
        self.assertEqual(exp_data["exported"], 1, f"export errors: {exp_data.get('errors')}")
        out_mp4 = exp_data["tasks"][0]["export_path"]
        self.assertTrue(out_mp4 and os.path.isfile(out_mp4) and os.path.getsize(out_mp4) > 1024)

    def test_04_atlas_music_composer_batch_colab(self) -> None:
        # 1. Creative Atlas CRUD
        atlas_dir = self.root / "atlas_store"
        self.assertEqual(self.client.post("/api/atlas/root", json={"root_dir": str(atlas_dir)}).status_code, 200)
        r_ac = self.client.post("/api/atlas/card", json={
            "card": {"title": "开场黄金三秒钩子", "category": "爆款开场", "tags": ["高留存"], "summary": "测试图鉴摘要"}
        })
        self.assertEqual(r_ac.status_code, 200)
        cid = r_ac.json()["card"]["id"]
        self.assertEqual(self.client.post(f"/api/atlas/pin/{cid}?pinned=true").status_code, 200)
        self.assertEqual(len(self.client.get("/api/atlas/overview").json()["cards"]), 1)
        self.assertEqual(self.client.delete(f"/api/atlas/card/{cid}").status_code, 200)

        # 2. Music Library CRUD + local audio import
        r_mt = self.client.post("/api/music/tasks/add", json={"title": "温暖钢琴", "prompt": "warm solo piano", "tags": ["温暖"]})
        self.assertEqual(r_mt.status_code, 200)
        wav = self.root / "sample_bgm.wav"
        _make_tiny_wav(wav, duration=1.0)
        r_mi = self.client.post("/api/music/import", json={"file_paths": [str(wav)], "tags": ["治愈"]})
        self.assertEqual(r_mi.status_code, 200)
        self.assertEqual(r_mi.json()["imported"], 1)
        m_ov = self.client.get("/api/music/overview").json()
        self.assertGreaterEqual(len(m_ov["tracks"]), 1)
        self.assertGreaterEqual(len(m_ov["tasks"]), 1)

        # 3. Composer scan + real FFmpeg merge
        comp_dir = self.root / "comp_clips"
        _make_tiny_mp4(comp_dir / "01.mp4", duration=1.0, color="red")
        _make_tiny_mp4(comp_dir / "02.mp4", duration=1.0, color="green")
        sc = self.client.post("/api/composer/scan-folder", json={"folder_path": str(comp_dir)}).json()
        self.assertEqual(len(sc["clips"]), 2)
        mg = self.client.post("/api/composer/merge", json={"clip_paths": [c["path"] for c in sc["clips"]]})
        self.assertEqual(mg.status_code, 200, mg.text)
        self.assertTrue(os.path.isfile(mg.json()["output_path"]))

        # 4. Batch Gen CRUD + single_prompt=True enforcement
        r_bp = self.client.post("/api/batch/projects", json={
            "name": "多行不拆分测试",
            "images": [{"path": str(self.root / "a.png"), "prompt": "第一行\n第二行\n第三行", "duration": 5}],
        })
        self.assertEqual(r_bp.status_code, 200)
        proj = r_bp.json()["project"]
        self.assertEqual(len(proj["images"]), 1)
        self.assertTrue(proj["images"][0]["single_prompt"])
        self.assertIn("\n", proj["images"][0]["prompt"])
        self.assertEqual(self.client.delete(f"/api/batch/projects/{proj['id']}").status_code, 200)

        # 5. Colab Pool CRUD
        r_cn = self.client.post("/api/colab/node", json={"node": {"name": "TestA100", "account_tier": "Pro+", "preferred_gpu": "A100"}})
        self.assertEqual(r_cn.status_code, 200)
        nid = r_cn.json()["node"]["node_id"]
        self.assertEqual(self.client.get("/api/colab/overview").json()["summary"]["total"], 1)
        self.assertEqual(self.client.delete(f"/api/colab/node/{nid}").status_code, 200)


if __name__ == "__main__":
    unittest.main()
