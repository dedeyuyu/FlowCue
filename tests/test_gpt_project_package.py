# -*- coding: utf-8 -*-
"""Comprehensive tests for Full-Auto Image Project export/import (.fcproj) and Creative Atlas dedup/exclusion."""
from __future__ import annotations

import json
import os
import sys
import zipfile
from pathlib import Path

import pytest

ROOT_DIR = Path(__file__).resolve().parent.parent
if str(ROOT_DIR) not in sys.path:
    sys.path.insert(0, str(ROOT_DIR))

from models.creative_atlas_model import CreativeAtlasModel
from models.gpt_image_model import (
    GPT_STAGE_ASSETS,
    GPT_STAGE_KEYFRAMES,
    PROJECT_INTAKE_FILENAME,
    REVIEW_NOTES_FILENAME,
    SLOTS_MANIFEST_FILENAME,
    GptImageModel,
)
from services.gpt_project_package import (
    PACKAGE_MANIFEST_NAME,
    PORTABLE_ROOT_TOKEN,
    collect_export_preview,
    export_gpt_projects_individually,
    export_gpt_projects_package,
    import_gpt_projects_package,
    inspect_gpt_project_package,
    match_local_atlas_card,
)


def _write_png_stub(path: Path, payload: bytes = b"\x89PNG\r\n\x1a\nFAKEPNGDATA") -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(payload)
    return path


def _make_machine_a_env(tmp_path: Path):
    ws_a = tmp_path / "machine_a_ws"
    root_a = tmp_path / "machine_a_projects"
    atlas_a_dir = tmp_path / "machine_a_atlas"
    ext_dir = tmp_path / "machine_a_external"
    ext_dir.mkdir(parents=True, exist_ok=True)

    model_a = GptImageModel(workspace_dir=ws_a)
    model_a.set_projects_root_dir(root_a)
    atlas_a = CreativeAtlasModel(atlas_a_dir)
    atlas_a.ensure_initialized()

    # Create 4 atlas cards on Machine A to test all dedup tiers + new + export exclusion
    c_same_id = atlas_a.save_card(
        {
            "id": "card_id_dup",
            "title": "A端ID相同卡",
            "category": "plot",
            "cli_alias": "id_dup",
            "summary": "测试 ID 匹配",
            "core_principles": "第一原则：开头两秒必须抛悬念钩子制造认知冲突。",
            "prompt_blueprint": "HOOK: ...",
            "tags": ["钩子"],
        }
    )
    c_alias_dup = atlas_a.save_card(
        {
            "id": "card_a_alias",
            "title": "A端别名卡",
            "category": "camera_motion",
            "cli_alias": "whip_pan",
            "summary": "测试别名匹配",
            "core_principles": "甩镜遮挡必须不超过 0.5 秒。",
            "prompt_blueprint": "WHIP PAN -> REVEAL",
        }
    )
    c_brand_new = atlas_a.save_card(
        {
            "id": "card_brand_new",
            "title": "全新神圣光影卡",
            "category": "image_look",
            "cli_alias": "holy_light_new",
            "summary": "全新方法论",
            "core_principles": "逆光轮廓光搭配柔和丁达尔光束提升神圣感。",
            "prompt_blueprint": "Backlit volumetric golden rays, DSLR 50mm.",
        },
        attach_media_paths=[_write_png_stub(ext_dir / "atlas_sample.png", b"\x89PNG\r\n\x1a\nATLASMEDIA1")],
    )
    c_excluded = atlas_a.save_card(
        {
            "id": "card_to_exclude",
            "title": "不希望导出的私有卡",
            "category": "plot",
            "cli_alias": "private_only",
            "summary": "应被排除",
            "core_principles": "私有规则仅留员工A本机。",
            "prompt_blueprint": "PRIVATE",
        }
    )
    c_extra_unlinked = atlas_a.save_card(
        {
            "id": "card_extra_unlinked",
            "title": "未关联但想额外分享的新卡",
            "category": "video_fx",
            "cli_alias": "extra_fx",
            "summary": "额外新图鉴",
            "core_principles": "白羽漂浮与轻微慢动作强化高光震撼。",
            "prompt_blueprint": "Slow motion feathers drift.",
        }
    )

    pname = "T000201-小溪-测试交接-2026-12-28"
    info = model_a.create_project(pname)
    pdir = Path(info["project_dir"])

    # 01_剧本与分镜：保留 md/json，排除 ref_video.mp4、其他视频与 ref_shots 临时拆帧
    sdir = pdir / "01_剧本与分镜"
    (sdir / "01_完整剧本与双引擎节拍表.md").write_text("# 完整剧本\n内容完整", encoding="utf-8")
    (sdir / "ref_shots_blueprint.json").write_text(json.dumps({"shots": [{"id": 1}]}, ensure_ascii=False), encoding="utf-8")
    (sdir / "ref_video.mp4").write_bytes(b"FAKE_REF_VIDEO_SHOULD_NOT_BE_PACKED" * 200)
    (sdir / "extra_clip.MOV").write_bytes(b"FAKE_EXTRA_VIDEO")
    (sdir / "ref_shots" / "shot_001.png").parent.mkdir(parents=True, exist_ok=True)
    _write_png_stub(sdir / "ref_shots" / "shot_001.png")

    # 02_资产库_Batch1：保留资产图与档案卡，排除 返修/ 与 已删除/
    adir = pdir / "02_资产库_Batch1"
    asset_img = _write_png_stub(adir / "C1_主角四宫格.png", b"\x89PNG\r\n\x1a\nASSET1")
    (adir / "角色固定外貌与全身服色档案卡.md").write_text("C1: 蓝外套", encoding="utf-8")
    _write_png_stub(adir / "返修" / "old_bad.png", b"\x89PNG\r\n\x1a\nOLD")
    _write_png_stub(adir / "已删除" / "deleted.png", b"\x89PNG\r\n\x1a\nDEL")

    # 03_剧情关键帧_Batch2：保留关键帧，排除 已删除/
    kdir = pdir / "03_剧情关键帧_Batch2"
    kf_img = _write_png_stub(kdir / "01.png", b"\x89PNG\r\n\x1a\nKF01")
    _write_png_stub(kdir / "已删除" / "old_kf.png", b"\x89PNG\r\n\x1a\nDELKF")

    # 项目外引用的参考图与主唱歌曲
    ext_ref = _write_png_stub(ext_dir / "external_ref.png", b"\x89PNG\r\n\x1a\nEXTREF")
    ext_song = ext_dir / "lead_song.mp3"
    ext_song.write_bytes(b"ID3_FAKE_MP3_SONG_DATA")

    # 04_FlowCue任务单 & 05_Muse视频提示词与派单
    task_manifest = pdir / "04_FlowCue任务单" / "flowcue_gpt_batch2_keyframes.json"
    task_manifest.write_text(
        json.dumps(
            {
                "project_name": pname,
                "tasks": [
                    {
                        "name": "01",
                        "prompt": "test kf",
                        "reference_images": [str(asset_img), str(ext_ref), "https://example.com/keep.png"],
                        "output_dir": str(kdir),
                    }
                ],
            },
            ensure_ascii=False,
            indent=2,
        ),
        encoding="utf-8",
    )
    (pdir / "05_Muse视频提示词与派单" / "SEG01.txt").write_text("Muse prompt", encoding="utf-8")

    # Add tasks into model_a
    model_a.tasks.append(
        model_a._normalize_task(
            {
                "id": "gpt_asset_01",
                "name": "C1_主角四宫格",
                "prompt": "四宫格绿幕资产",
                "images": ["https://example.com/remote.png"],
                "project_name": pname,
                "stage": GPT_STAGE_ASSETS,
                "output_dir": str(adir),
                "saved_files": [str(asset_img)],
                "status": "success",
            }
        )
    )
    model_a.tasks.append(
        model_a._normalize_task(
            {
                "id": "gpt_kf_01",
                "name": "01",
                "prompt": "第一帧",
                "images": [str(asset_img), str(ext_ref)],
                "project_name": pname,
                "stage": GPT_STAGE_KEYFRAMES,
                "output_dir": str(kdir),
                "saved_files": [str(kf_img)],
                "status": "running",  # should be downgraded to pending on export/import
            }
        )
    )
    model_a.save(sync_manifests=True, manifest_projects=[pname])

    model_a.save_project_review_notes(
        pname,
        {
            "project_note": "整体配色偏暖",
            "items": {
                "gpt_kf_01": {"image_path": str(kf_img), "status": "approved", "note": "通过"},
            },
        },
    )
    model_a.save_project_intake(
        pname,
        {
            "task_code": "T000201",
            "manager": "小溪",
            "ref_url": "https://example.com/video",
            "ref_video_path": str(sdir / "ref_video.mp4"),
            "boss_note": "保持原反转节奏",
            "foreign_script": "Hola amigos",
            "song_asset": {"path": str(ext_song), "title": "主唱测试曲", "duration_s": 62.5},
            "atlas_recipe": {
                "mode": "manual",
                "card_ids": [c_same_id["id"], c_alias_dup["id"], c_brand_new["id"], c_excluded["id"]],
            },
        },
    )

    return {
        "model_a": model_a,
        "atlas_a": atlas_a,
        "project_name": pname,
        "project_dir": pdir,
        "cards": {
            "id_dup": c_same_id,
            "alias_dup": c_alias_dup,
            "brand_new": c_brand_new,
            "excluded": c_excluded,
            "extra_unlinked": c_extra_unlinked,
        },
    }


def _make_machine_b_env(tmp_path: Path):
    ws_b = tmp_path / "machine_b_ws"
    root_b = tmp_path / "machine_b_projects"
    atlas_b_dir = tmp_path / "machine_b_atlas"
    model_b = GptImageModel(workspace_dir=ws_b)
    model_b.set_projects_root_dir(root_b)
    atlas_b = CreativeAtlasModel(atlas_b_dir)
    atlas_b.ensure_initialized()

    # Pre-seed local cards on Machine B with matching id & matching alias (different id!)
    local_id_dup = atlas_b.save_card(
        {
            "id": "card_id_dup",
            "title": "B端已有同ID卡",
            "category": "plot",
            "summary": "B端已存在",
            "core_principles": "B端本地版本原则",
            "prompt_blueprint": "LOCAL",
        }
    )
    local_alias_dup = atlas_b.save_card(
        {
            "id": "local_whip_999",
            "title": "B端自己的甩镜卡",
            "category": "camera_motion",
            "cli_alias": "whip_pan",
            "summary": "别名冲突应复用",
            "core_principles": "B端本地甩镜规则",
            "prompt_blueprint": "LOCAL WHIP",
        }
    )
    return {
        "model_b": model_b,
        "atlas_b": atlas_b,
        "local_id_dup": local_id_dup,
        "local_alias_dup": local_alias_dup,
    }


def test_atlas_four_tier_dedup_matcher():
    local = [
        {"id": "c1", "category": "plot", "cli_alias": "hook_a", "title": "悬念钩子", "core_principles": "A", "prompt_blueprint": "B"},
        {
            "id": "c2",
            "category": "image_look",
            "cli_alias": "",
            "title": "柔光电影质感",
            "core_principles": "真实自然光影，避免过度磨皮与塑料反光。",
            "prompt_blueprint": "Shot on 35mm DSLR, natural skin texture, gentle key light.",
        },
    ]
    assert match_local_atlas_card({"id": "c1", "title": "其它", "category": "costume"}, local)[1] == "id"
    assert match_local_atlas_card({"id": "x1", "cli_alias": "#HOOK_A", "title": "其它", "category": "costume"}, local)[1] == "alias"
    assert match_local_atlas_card({"id": "x2", "category": "plot", "title": "悬念 钩子！"}, local)[1] == "title"
    m_fp, reason_fp = match_local_atlas_card(
        {
            "id": "x3",
            "category": "video_fx",
            "title": "完全不同标题",
            "core_principles": "真实自然光影，避免过度磨皮与塑料反光",
            "prompt_blueprint": "shot on 35mm dslr natural skin texture gentle key light",
        },
        local,
    )
    assert m_fp is not None and m_fp["id"] == "c2" and reason_fp == "content"
    assert match_local_atlas_card({"id": "x4", "category": "plot", "title": "全新卡片", "core_principles": "短"}, local) == (None, "")


def test_export_excludes_ref_video_temp_rework_and_excluded_atlas(tmp_path: Path):
    env_a = _make_machine_a_env(tmp_path)
    pname = env_a["project_name"]
    preview = collect_export_preview(env_a["model_a"], [pname], atlas_model=env_a["atlas_a"])
    assert len(preview["projects"]) == 1
    assert preview["projects"][0]["assets_images"] == 1
    assert preview["projects"][0]["keyframes_images"] == 1
    assert preview["projects"][0]["has_song"] is True
    assert set(preview["linked_atlas_ids"]) == {
        "card_id_dup",
        "card_a_alias",
        "card_brand_new",
        "card_to_exclude",
    }

    pkg_path = tmp_path / "exports" / "handoff.fcproj"
    res = export_gpt_projects_package(
        env_a["model_a"],
        [pname],
        pkg_path,
        atlas_model=env_a["atlas_a"],
        excluded_atlas_card_ids=["card_to_exclude"],
        app_version="2.1.48",
    )
    assert res["ok"] is True
    assert pkg_path.is_file()
    assert "card_to_exclude" not in res["atlas_exported"]
    assert "card_to_exclude" in res["atlas_excluded"]

    with zipfile.ZipFile(pkg_path, "r") as zf:
        names = [n.replace("\\", "/") for n in zf.namelist()]
        # Excluded files MUST NOT exist
        assert not any("ref_video.mp4" in n for n in names)
        assert not any("extra_clip.MOV" in n for n in names)
        assert not any("/ref_shots/" in n for n in names)
        assert not any("/返修/" in n for n in names)
        assert not any("/已删除/" in n for n in names)
        assert not any("card_to_exclude" in n for n in names)

        # Kept files MUST exist
        assert f"projects/{pname}/01_剧本与分镜/01_完整剧本与双引擎节拍表.md" in names
        assert f"projects/{pname}/01_剧本与分镜/ref_shots_blueprint.json" in names
        assert f"projects/{pname}/02_资产库_Batch1/C1_主角四宫格.png" in names
        assert f"projects/{pname}/02_资产库_Batch1/角色固定外貌与全身服色档案卡.md" in names
        assert f"projects/{pname}/02_资产库_Batch1/歌曲资产/lead_song.mp3" in names
        assert f"projects/{pname}/03_剧情关键帧_Batch2/01.png" in names
        assert f"projects/{pname}/05_Muse视频提示词与派单/SEG01.txt" in names
        assert any(n.startswith(f"projects/{pname}/_extra_refs/") and n.endswith("external_ref.png") for n in names)
        assert "atlas/cards/card_brand_new/card.json" in names
        assert PACKAGE_MANIFEST_NAME in names

        # Check portable tokens inside exported JSONs
        intake_pkg = json.loads(zf.read(f"projects/{pname}/{PROJECT_INTAKE_FILENAME}").decode("utf-8"))
        assert intake_pkg["ref_video_path"] == ""
        assert intake_pkg["ref_url"] == "https://example.com/video"
        assert intake_pkg["song_asset"]["path"].startswith(PORTABLE_ROOT_TOKEN)


def test_import_rebases_paths_dedups_atlas_and_remaps_recipe(tmp_path: Path):
    env_a = _make_machine_a_env(tmp_path)
    env_b = _make_machine_b_env(tmp_path)
    pname = env_a["project_name"]

    pkg_path = tmp_path / "handoff_full.fcproj"
    export_gpt_projects_package(
        env_a["model_a"],
        [pname],
        pkg_path,
        atlas_model=env_a["atlas_a"],
        include_atlas_card_ids=["card_id_dup", "card_a_alias", "card_brand_new", "card_extra_unlinked"],
        excluded_atlas_card_ids=["card_to_exclude"],
    )

    insp = inspect_gpt_project_package(pkg_path, env_b["model_b"], atlas_model=env_b["atlas_b"])
    status_by_id = {c["id"]: c for c in insp["atlas_cards"]}
    assert status_by_id["card_id_dup"]["status"] == "exists_local"
    assert status_by_id["card_id_dup"]["match_reason"] == "id"
    assert status_by_id["card_a_alias"]["status"] == "exists_local"
    assert status_by_id["card_a_alias"]["matched_local_id"] == "local_whip_999"
    assert status_by_id["card_brand_new"]["status"] == "new"
    assert status_by_id["card_extra_unlinked"]["status"] == "new"

    # Import on B: create card_brand_new, EXCLUDE card_extra_unlinked
    imp = import_gpt_projects_package(
        pkg_path,
        env_b["model_b"],
        atlas_model=env_b["atlas_b"],
        import_new_atlas_card_ids=["card_brand_new"],
        excluded_atlas_card_ids=["card_extra_unlinked"],
    )
    assert imp["ok"] is True
    assert len(imp["projects_imported"]) == 1
    assert [c["local_id"] for c in imp["atlas_created"]] == ["card_brand_new"]
    assert len(imp["atlas_reused"]) == 2
    assert "card_extra_unlinked" in imp["atlas_excluded"]

    # Verify Machine B atlas count: 2 initial + 1 new = 3 (NO duplicates!)
    b_cards = {c["id"]: c for c in env_b["atlas_b"].list_cards(limit=100)}
    assert set(b_cards.keys()) == {"card_id_dup", "local_whip_999", "card_brand_new"}
    assert len(b_cards["card_brand_new"]["media_abs_paths"]) == 1

    # Verify Machine B project paths all rebased to machine_b_projects (ZERO machine_a leak!)
    target_dir = env_b["model_b"].get_project_dir(pname)
    assert "machine_b_projects" in str(target_dir)

    b_intake = env_b["model_b"].load_project_intake(pname)
    assert "machine_a" not in b_intake["song_asset"]["path"]
    assert Path(b_intake["song_asset"]["path"]).is_file()
    assert b_intake["ref_video_path"] == ""
    # card_a_alias remapped to local_whip_999; excluded card_to_exclude pruned!
    assert b_intake["atlas_recipe"]["card_ids"] == ["card_id_dup", "local_whip_999", "card_brand_new"]

    b_tasks = [t for t in env_b["model_b"].tasks if t["project_name"] == pname]
    assert len(b_tasks) == 2
    kf_task = next(t for t in b_tasks if t["stage"] == GPT_STAGE_KEYFRAMES)
    assert kf_task["status"] == "pending"  # running was reset cleanly
    assert "machine_a" not in kf_task["output_dir"]
    assert all("machine_a" not in p for p in kf_task["images"])
    assert all(Path(p).is_file() for p in kf_task["images"])
    assert all("machine_a" not in p for p in kf_task["saved_files"])

    b_asset_task = next(t for t in b_tasks if t["stage"] == GPT_STAGE_ASSETS)
    assert b_asset_task["images"] == ["https://example.com/remote.png"]

    # Check 04_FlowCue任务单 rewritten
    b_manifest = json.loads((target_dir / "04_FlowCue任务单" / "flowcue_gpt_batch2_keyframes.json").read_text(encoding="utf-8"))
    ref_list = b_manifest["tasks"][0]["reference_images"]
    assert ref_list[2] == "https://example.com/keep.png"
    assert "machine_a" not in ref_list[0] and Path(ref_list[0]).is_file()
    assert "machine_a" not in ref_list[1] and Path(ref_list[1]).is_file()

    # Check review notes rewritten
    b_rn = env_b["model_b"].load_project_review_notes(pname)
    assert "machine_a" not in b_rn["items"]["gpt_kf_01"]["image_path"]
    assert Path(b_rn["items"]["gpt_kf_01"]["image_path"]).is_file()


def test_import_conflict_policies_and_unconfigured_atlas(tmp_path: Path):
    env_a = _make_machine_a_env(tmp_path)
    pname = env_a["project_name"]
    pkg = tmp_path / "single.fcproj"
    export_gpt_projects_package(env_a["model_a"], [pname], pkg, atlas_model=env_a["atlas_a"])

    # Import into same workspace (conflict!) with rename -> new folder & fresh task IDs
    res_ren = import_gpt_projects_package(pkg, env_a["model_a"], conflict_policy="rename", atlas_model=None)
    assert res_ren["projects_imported"][0]["renamed"] is True
    new_name = res_ren["projects_imported"][0]["target_name"]
    assert new_name != pname
    assert len(res_ren["atlas_skipped_unconfigured"]) > 0
    orig_ids = {t["id"] for t in env_a["model_a"].tasks if t["project_name"] == pname}
    new_ids = {t["id"] for t in env_a["model_a"].tasks if t["project_name"] == new_name}
    assert orig_ids and new_ids and orig_ids.isdisjoint(new_ids)

    # Skip policy leaves existing untouched
    res_skip = import_gpt_projects_package(pkg, env_a["model_a"], conflict_policy="skip", atlas_model=None)
    assert res_skip["projects_skipped"] == [pname]

    # Overwrite policy succeeds without duplicating task rows
    res_ov = import_gpt_projects_package(pkg, env_a["model_a"], conflict_policy="overwrite", atlas_model=None)
    assert res_ov["projects_imported"][0]["target_name"] == pname
    assert len([t for t in env_a["model_a"].tasks if t["project_name"] == pname]) == 2


def test_individual_export_and_zip_slip_guard(tmp_path: Path):
    env_a = _make_machine_a_env(tmp_path)
    p1 = env_a["project_name"]
    p2 = "T000202-小溪-第二个项目-2026-12-28"
    env_a["model_a"].create_project(p2)

    out_dir = tmp_path / "split_out"
    res = export_gpt_projects_individually(
        env_a["model_a"], [p1, p2], out_dir, atlas_model=env_a["atlas_a"], excluded_atlas_card_ids=["card_to_exclude"]
    )
    assert len(res["packages"]) == 2
    assert (out_dir / f"{p1}.fcproj").is_file()
    assert (out_dir / f"{p2}.fcproj").is_file()

    # Inject Zip-Slip member and verify it never escapes target directory
    mal_pkg = tmp_path / "mal.fcproj"
    with zipfile.ZipFile(out_dir / f"{p1}.fcproj", "r") as zin, zipfile.ZipFile(mal_pkg, "w") as zout:
        for item in zin.infolist():
            zout.writestr(item, zin.read(item.filename))
        zout.writestr(f"projects/{p1}/../../escaped_evil.txt", b"EVIL")

    ws_c = tmp_path / "c_ws"
    root_c = tmp_path / "c_root"
    model_c = GptImageModel(workspace_dir=ws_c)
    model_c.set_projects_root_dir(root_c)
    import_gpt_projects_package(mal_pkg, model_c, atlas_model=None)
    assert not (tmp_path / "escaped_evil.txt").exists()
    assert not (root_c / "escaped_evil.txt").exists()


def test_dialogs_headless_smoke(tmp_path: Path, monkeypatch):
    monkeypatch.setenv("QT_QPA_PLATFORM", "offscreen")
    from PyQt6.QtWidgets import QApplication
    from views.gpt_package_dialog import ExportGptProjectDialog, ImportGptProjectDialog

    app = QApplication.instance() or QApplication([])
    assert app is not None

    env_a = _make_machine_a_env(tmp_path)
    env_b = _make_machine_b_env(tmp_path)
    pname = env_a["project_name"]

    exp_dlg = ExportGptProjectDialog(env_a["model_a"], [pname], atlas_model=env_a["atlas_a"])
    assert exp_dlg.list_projects.count() == 1
    assert len(exp_dlg._checked_atlas_ids) == 4
    exp_dlg._on_atlas_exclude_all()
    assert len(exp_dlg._checked_atlas_ids) == 0
    exp_dlg._on_atlas_select_only_linked()
    assert len(exp_dlg._checked_atlas_ids) == 4
    exp_dlg.close()

    pkg = tmp_path / "ui_smoke.fcproj"
    export_gpt_projects_package(env_a["model_a"], [pname], pkg, atlas_model=env_a["atlas_a"])
    imp_dlg = ImportGptProjectDialog(pkg, env_b["model_b"], atlas_model=env_b["atlas_b"])
    assert imp_dlg.list_projects.count() == 1
    assert imp_dlg.list_atlas.count() == 4
    assert imp_dlg._checked_new_atlas == {"card_brand_new", "card_to_exclude"}
    imp_dlg._set_all_new_atlas_checked(False)
    assert imp_dlg._checked_new_atlas == set()
    imp_dlg.close()
