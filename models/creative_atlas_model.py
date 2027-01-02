# -*- coding: utf-8 -*-
"""
📚 创作图鉴数据模型 (CreativeAtlasModel)。

核心设计：
1. 强制要求在「⚙️ 统一设置 -> 📁 目录路径 -> 📚 创作图鉴存储目录」配置根目录后使用，支持随时迁移。
2. 8 大默认可扩板块：
   - plot            🎬 剧情创作与反转模板
   - character       👤 人物、神圣与奇观形象
   - costume         👗 服装设计与年代配饰
   - scene_prop      🏛️ 场景、光影建筑与核心道具
   - image_look      🎨 图片观感、质感与摄影布光
   - camera_motion   🎥 运镜与多镜衔接句式
   - video_fx        ✨ 视频特效、动作张力与观感
   - sound_music     🎵 声音、情绪声场与音乐氛围
3. 卡片完全自包含：`<atlas_root>/cards/<card_id>/card.json` + `cover.jpg` + `media/*`，
   根目录维护 `atlas_manifest.json`（含分类清单与紧凑轻量索引，供 AI 按需浏览而不污染上下文）。
"""

from __future__ import annotations

import copy
import json
import os
import shutil
import subprocess
import time
import uuid
import zipfile
from pathlib import Path
from typing import Any, Optional

from PIL import Image, ImageOps

from services.ffmpeg_helper import FFmpegHelper

DEFAULT_ATLAS_CATEGORIES = [
    {"id": "plot", "name": "剧情创作", "icon": "🎬", "group": "story", "description": "悬疑开场、猎奇钩子、高情绪反转、节奏节拍卡"},
    {"id": "character", "name": "人物与神圣形象", "icon": "👤", "group": "story", "description": "天使/神圣光影/反派微表情/年龄特征人物档案卡"},
    {"id": "costume", "name": "服装设计", "icon": "👗", "group": "story", "description": "材质、配色、历史/当代穿搭一致性卡"},
    {"id": "scene_prop", "name": "场景与核心道具", "icon": "🏛️", "group": "story", "description": "正反机位时空结构、暗线信物与道具规范卡"},
    {"id": "image_look", "name": "图片观感与布光", "icon": "🎨", "group": "story", "description": "RAW DSLR 电影质感、肤质纹理与景别构图卡"},
    {"id": "camera_motion", "name": "运镜与分镜句式", "icon": "🎥", "group": "story", "description": "一镜到底、希区柯克变焦、甩镜转场与多镜句式卡"},
    {"id": "video_fx", "name": "视频特效与观感", "icon": "✨", "group": "story", "description": "强画面冲击力、神迹特效、动态物理与动作表现卡"},
    {"id": "sound_music", "name": "声音与音乐氛围", "icon": "🎵", "group": "story", "description": "环境声场、微动作音效与情绪音乐搭配卡"},
    # ── 合拍（制作合成）4 大专项板块 ──
    {"id": "duet_reaction", "name": "合拍·人物反应", "icon": "😮", "group": "duet", "description": "合拍真实反应镜头：微表情递进、静默专注不说话防嘴型穿帮、眼神聚焦与循环闭环词"},
    {"id": "duet_layout", "name": "合拍·分屏排版", "icon": "🧩", "group": "duet", "description": "合拍多格/斜线/上下/画中画分屏排版：主次比例、多人物防重复搭配与卡片安全区"},
    {"id": "duet_title_card", "name": "合拍·标题卡片", "icon": "🏷️", "group": "duet", "description": "合拍片头标题卡片视觉设计：字体层级、关键词高亮配色、底框描边质感与画面落点位置"},
    {"id": "duet_phone_card", "name": "合拍·电话卡片", "icon": "📞", "group": "duet", "description": "合拍 30 秒电话/WhatsApp 引导卡片设计：双色分层、图标搭配、信任感配色与防遮挡落点"},
]

DUET_ATLAS_CATEGORY_IDS = frozenset({"duet_reaction", "duet_layout", "duet_title_card", "duet_phone_card"})
STORY_ATLAS_CATEGORY_IDS = frozenset({"plot", "character", "costume", "scene_prop", "image_look", "camera_motion", "video_fx", "sound_music"})

ATLAS_TARGET_STAGES = (
    "script",
    "assets",
    "keyframes",
    "video_prompt",
    "review",
    "duet_reaction",
    "duet_layout",
    "duet_cards",
)
ATLAS_STAGE_LABELS = {
    "script": "步骤2·剧本创作",
    "assets": "步骤4·资产出图",
    "keyframes": "步骤4·关键帧",
    "video_prompt": "步骤6·视频提示词",
    "review": "步骤8·审片与快修",
    "duet_reaction": "合拍·人物反应词",
    "duet_layout": "合拍·分屏排版",
    "duet_cards": "合拍·标题与电话卡",
}

IMAGE_EXTS = {".png", ".jpg", ".jpeg", ".webp", ".bmp"}
VIDEO_EXTS = {".mp4", ".mov", ".mkv", ".webm", ".avi"}


def _safe_slug(raw: str, fallback: str = "card") -> str:
    cleaned = "".join(ch if ch.isalnum() or ch in ("_", "-") else "_" for ch in str(raw or "").strip())
    return cleaned.strip("_")[:48] or fallback


def generate_cover_thumbnail(src_path: str | Path, dst_path: str | Path, max_size: tuple[int, int] = (960, 960)) -> bool:
    """使用 Pillow 为图片或 FFmpegHelper 为视频首帧生成压缩封面临时图 cover.jpg。"""
    src = Path(src_path)
    dst = Path(dst_path)
    if not src.is_file():
        return False
    dst.parent.mkdir(parents=True, exist_ok=True)
    ext = src.suffix.lower()
    try:
        if ext in IMAGE_EXTS:
            with Image.open(src) as im:
                im = ImageOps.exif_transpose(im).convert("RGB")
                im.thumbnail(max_size, Image.Resampling.LANCZOS)
                im.save(dst, format="JPEG", quality=86)
            return dst.is_file()
        if ext in VIDEO_EXTS:
            ff_bin = FFmpegHelper.get_ffmpeg_path()
            flags = subprocess.CREATE_NO_WINDOW if os.name == "nt" else 0
            tmp_png = dst.with_suffix(".frame.png")
            res = subprocess.run(
                [ff_bin, "-y", "-ss", "0.1", "-i", str(src), "-vframes", "1", "-q:v", "2", str(tmp_png)],
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                timeout=15,
                creationflags=flags,
            )
            if res.returncode == 0 and tmp_png.is_file():
                with Image.open(tmp_png) as im:
                    im = im.convert("RGB")
                    im.thumbnail(max_size, Image.Resampling.LANCZOS)
                    im.save(dst, format="JPEG", quality=86)
                tmp_png.unlink(missing_ok=True)
                return dst.is_file()
            tmp_png.unlink(missing_ok=True)
    except Exception:
        return False
    return False


class CreativeAtlasModel:
    """自包含模块化「📚 创作图鉴」数据仓库。"""

    MANIFEST_FILE = "atlas_manifest.json"
    CARDS_DIR = "cards"

    def __init__(self, root_dir: str | Path = ""):
        self.root_dir: Path | None = Path(str(root_dir).strip()) if str(root_dir or "").strip() else None
        self._db_instance = None
        self._db_root_key = ""

    def set_root_dir(self, root_dir: str | Path) -> None:
        raw = str(root_dir or "").strip()
        self.root_dir = Path(raw) if raw else None
        self._db_instance = None
        self._db_root_key = ""

    def _index_db(self):
        root = self._require_root()
        rkey = str(root)
        if self._db_instance is None or self._db_root_key != rkey:
            from services.local_index_db import LocalIndexDB
            self._db_instance = LocalIndexDB(root / ".atlas_index.sqlite3")
            self._db_root_key = rkey
        return self._db_instance

    def is_configured(self) -> bool:
        return self.root_dir is not None and bool(str(self.root_dir).strip())

    def _require_root(self) -> Path:
        if not self.is_configured() or self.root_dir is None:
            raise ValueError("尚未配置「📚 创作图鉴存储目录」，请先在「⚙️ 统一设置 -> 📁 目录路径」完成设置。")
        return self.root_dir

    def _manifest_path(self) -> Path:
        return self._require_root() / self.MANIFEST_FILE

    def _cards_root(self) -> Path:
        return self._require_root() / self.CARDS_DIR

    def ensure_initialized(self) -> Path:
        root = self._require_root()
        root.mkdir(parents=True, exist_ok=True)
        (root / self.CARDS_DIR).mkdir(parents=True, exist_ok=True)
        mpath = self._manifest_path()
        if not mpath.is_file():
            manifest = {
                "version": 1,
                "updated_at": time.time(),
                "categories": copy.deepcopy(DEFAULT_ATLAS_CATEGORIES),
                "index": [],
            }
            self._write_json(mpath, manifest)
        return root

    @staticmethod
    def _write_json(path: Path, data: Any) -> None:
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp = path.with_suffix(".tmp")
        tmp.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
        tmp.replace(path)

    def _load_manifest(self) -> dict[str, Any]:
        self.ensure_initialized()
        mpath = self._manifest_path()
        try:
            data = json.loads(mpath.read_text(encoding="utf-8"))
        except Exception:
            data = {}
        cats = list(data.get("categories") or copy.deepcopy(DEFAULT_ATLAS_CATEGORIES))
        seen_ids = {c.get("id") for c in cats if isinstance(c, dict)}
        for d in DEFAULT_ATLAS_CATEGORIES:
            if d["id"] not in seen_ids:
                cats.append(dict(d))
        data["categories"] = cats
        if not isinstance(data.get("index"), list):
            data["index"] = []
        return data

    def list_categories(self) -> list[dict[str, str]]:
        if not self.is_configured():
            return copy.deepcopy(DEFAULT_ATLAS_CATEGORIES)
        mpath = self._manifest_path()
        cache = getattr(self, "_cats_cache", None)
        try:
            st = mpath.stat()
            sig = (str(mpath), int(getattr(st, "st_mtime_ns", int(st.st_mtime * 1e9))), int(st.st_size))
        except OSError:
            sig = None
        if sig is not None and cache is not None and cache[0] == sig:
            return copy.deepcopy(cache[1])
        cats = self._load_manifest()["categories"]
        if sig is not None:
            self._cats_cache = (sig, copy.deepcopy(cats))
        return cats

    def add_category(self, name: str, *, cat_id: str = "", icon: str = "📌", description: str = "") -> dict[str, str]:
        self.ensure_initialized()
        manifest = self._load_manifest()
        clean_name = str(name or "").strip()
        if not clean_name:
            raise ValueError("分类名称不能为空。")
        cid = _safe_slug(cat_id or clean_name, fallback=f"cat_{uuid.uuid4().hex[:6]}")
        for c in manifest["categories"]:
            if c["id"] == cid or c["name"] == clean_name:
                return dict(c)
        new_cat = {
            "id": cid,
            "name": clean_name,
            "icon": str(icon or "📌").strip() or "📌",
            "description": str(description or "").strip(),
        }
        manifest["categories"].append(new_cat)
        manifest["updated_at"] = time.time()
        self._write_json(self._manifest_path(), manifest)
        return new_cat

    def _normalize_card(self, raw: dict[str, Any], card_id: str) -> dict[str, Any]:
        cats = {c["id"] for c in self.list_categories()}
        cat = str(raw.get("category") or "plot").strip()
        if cat not in cats:
            cat = "plot"
        stages = [str(s).strip() for s in (raw.get("target_stages") or []) if str(s).strip() in ATLAS_TARGET_STAGES]
        if not stages:
            if cat == "plot":
                stages = ["script"]
            elif cat in ("camera_motion", "video_fx", "sound_music"):
                stages = ["video_prompt"]
            elif cat == "duet_reaction":
                stages = ["duet_reaction"]
            elif cat == "duet_layout":
                stages = ["duet_layout"]
            elif cat in ("duet_title_card", "duet_phone_card"):
                stages = ["duet_cards"]
            else:
                stages = ["assets"]
        tags = [str(t).strip() for t in (raw.get("tags") or []) if str(t).strip()]
        pitfalls = [str(p).strip() for p in (raw.get("pitfalls") or []) if str(p).strip()]
        now = time.time()
        return {
            "id": card_id,
            "title": str(raw.get("title") or "未命名方法论卡牌").strip(),
            "category": cat,
            "tags": tags,
            "summary": str(raw.get("summary") or "").strip(),
            "target_stages": stages,
            "core_principles": str(raw.get("core_principles") or "").strip(),
            "prompt_blueprint": str(raw.get("prompt_blueprint") or "").strip(),
            "pitfalls": pitfalls,
            "examples": list(raw.get("examples") or []),
            "media_files": [str(m) for m in (raw.get("media_files") or []) if str(m).strip()],
            "cover_file": str(raw.get("cover_file") or "").strip(),
            "rating": int(raw.get("rating") or 5),
            "use_count": int(raw.get("use_count") or 0),
            "pinned": bool(raw.get("pinned", False)),
            "cli_alias": str(raw.get("cli_alias") or "").strip(),
            "source_project": str(raw.get("source_project") or "").strip(),
            "source_url": str(raw.get("source_url") or "").strip(),
            "created_at": float(raw.get("created_at") or now),
            "updated_at": now,
        }

    def _card_dir(self, card_id: str) -> Path:
        return self._cards_root() / _safe_slug(card_id, "card")

    def save_card(
        self,
        card_data: dict[str, Any],
        *,
        attach_media_paths: list[str | Path] | None = None,
    ) -> dict[str, Any]:
        self.ensure_initialized()
        raw_id = str(card_data.get("id") or "").strip()
        card_id = _safe_slug(raw_id, "") if raw_id else f"card_{uuid.uuid4().hex[:8]}"
        cdir = self._card_dir(card_id)
        media_dir = cdir / "media"
        cdir.mkdir(parents=True, exist_ok=True)
        media_dir.mkdir(parents=True, exist_ok=True)

        existing = self.get_card(card_id) or {}
        merged = dict(existing)
        merged.update(card_data)
        norm = self._normalize_card(merged, card_id)

        # Copy any newly attached local media files into self-contained cards/<id>/media/
        rel_media = list(norm["media_files"])
        seen_rel = set(rel_media)
        for src_raw in (attach_media_paths or []):
            src = Path(str(src_raw))
            if not src.is_file():
                continue
            dest_name = src.name
            dest = media_dir / dest_name
            if src.resolve() != dest.resolve():
                if dest.exists():
                    dest_name = f"{src.stem}_{uuid.uuid4().hex[:4]}{src.suffix}"
                    dest = media_dir / dest_name
                shutil.copy2(src, dest)
            rel_path = f"media/{dest_name}"
            if rel_path not in seen_rel:
                seen_rel.add(rel_path)
                rel_media.append(rel_path)
        norm["media_files"] = rel_media

        # Generate cover.jpg from first image media (or first media fallback) if missing
        cover_dst = cdir / "cover.jpg"
        if not cover_dst.is_file() and rel_media:
            first_img_rel = next(
                (r for r in rel_media if Path(r).suffix.lower() in IMAGE_EXTS and (cdir / r).is_file()),
                rel_media[0],
            )
            first_abs = cdir / first_img_rel
            if generate_cover_thumbnail(first_abs, cover_dst):
                norm["cover_file"] = "cover.jpg"
        elif cover_dst.is_file():
            norm["cover_file"] = "cover.jpg"

        cjson = cdir / "card.json"
        self._write_json(cjson, norm)
        try:
            st = cjson.stat()
            mt_ns = int(getattr(st, "st_mtime_ns", int(st.st_mtime * 1e9)))
            self._index_db().upsert_atlas_card(self._require_root(), norm, mtime_ns=mt_ns)
        except Exception:
            pass
        self.rebuild_index()
        return self.get_card(card_id) or norm

    def get_card(self, card_id: str) -> Optional[dict[str, Any]]:
        if not self.is_configured():
            return None
        cdir = self._card_dir(card_id)
        cjson = cdir / "card.json"
        if not cjson.is_file():
            return None
        try:
            data = json.loads(cjson.read_text(encoding="utf-8"))
        except Exception:
            return None
        # Enrich runtime absolute paths (without polluting disk JSON)
        data["card_dir"] = str(cdir.resolve())
        cover_rel = str(data.get("cover_file") or "").strip()
        data["cover_abs_path"] = str((cdir / cover_rel).resolve()) if cover_rel and (cdir / cover_rel).is_file() else ""
        data["media_abs_paths"] = [
            str((cdir / rel).resolve()) for rel in (data.get("media_files") or []) if (cdir / rel).is_file()
        ]
        return data

    def resolve_card(self, card_id_or_alias: str) -> Optional[dict[str, Any]]:
        """Resolve a card either by exact `card_id` or by `#cli_alias` / `cli_alias`."""
        if not self.is_configured():
            return None
        raw = str(card_id_or_alias or "").strip()
        if not raw:
            return None
        card = self.get_card(raw)
        if card is not None:
            return card
        try:
            db = self._index_db()
            db.sync_atlas_root(self._require_root())
            matched_id = db.find_atlas_card_by_alias(self._require_root(), raw)
            if matched_id:
                return self.get_card(matched_id)
        except Exception:
            pass
        return None

    def set_card_pinned(self, card_id: str, pinned: bool) -> Optional[dict[str, Any]]:
        """Toggle AI-Preferred (`pinned`) flag for fast CLI/AI and UI prioritization."""
        if not self.is_configured():
            return None
        card = self.get_card(card_id)
        if not card:
            return None
        card["pinned"] = bool(pinned)
        return self.save_card(card)

    def delete_card(self, card_id: str) -> bool:
        if not self.is_configured():
            return False
        cdir = self._card_dir(card_id)
        if not cdir.is_dir():
            return False
        shutil.rmtree(cdir, ignore_errors=True)
        try:
            self._index_db().delete_atlas_card(self._require_root(), _safe_slug(card_id, "card"))
        except Exception:
            pass
        self.rebuild_index()
        return True

    def increment_use_count(self, card_ids: list[str]) -> None:
        if not self.is_configured() or not card_ids:
            return
        changed = False
        for cid in card_ids:
            cdir = self._card_dir(cid)
            cjson = cdir / "card.json"
            if not cjson.is_file():
                continue
            try:
                data = json.loads(cjson.read_text(encoding="utf-8"))
                data["use_count"] = int(data.get("use_count") or 0) + 1
                self._write_json(cjson, data)
                changed = True
            except Exception:
                pass
        if changed:
            self.rebuild_index()

    def rebuild_index(self) -> list[dict[str, Any]]:
        manifest = self._load_manifest()
        root = self._require_root()
        db = self._index_db()
        db.sync_atlas_root(root)
        rows = db.query_atlas_cards(root, limit=10000, compact=True)
        entries: list[dict[str, Any]] = []
        for it in rows:
            entries.append({
                "id": it["id"],
                "title": it["title"],
                "category": it["category"],
                "tags": it["tags"],
                "summary": it["summary"],
                "target_stages": it["target_stages"],
                "has_cover": it["has_cover"],
                "media_count": it["media_count"],
                "rating": it["rating"],
                "use_count": it["use_count"],
                "pinned": it.get("pinned", False),
                "cli_alias": it.get("cli_alias", ""),
                "source_url": it.get("source_url", ""),
                "updated_at": it["updated_at"],
            })
        manifest["index"] = entries
        manifest["updated_at"] = time.time()
        self._write_json(self._manifest_path(), manifest)
        return entries

    def build_compact_index(
        self,
        *,
        category: str = "",
        stage: str = "",
        pinned_only: bool = False,
        sync: bool = True,
    ) -> list[dict[str, Any]]:
        """返回给 AI / 界面筛选用的极简轻量索引（绝不含长正文与图片本体，SQLite 增量秒查）。"""
        if not self.is_configured():
            return []
        root = self._require_root()
        db = self._index_db()
        if sync:
            db.sync_atlas_root(root)
        return db.query_atlas_cards(root, category=category, stage=stage, pinned_only=pinned_only, limit=10000, compact=True)

    def list_cards(
        self,
        *,
        category: str = "",
        query: str = "",
        stage: str = "",
        tag: str = "",
        pinned_only: bool = False,
        limit: int = 200,
        sync: bool = True,
    ) -> list[dict[str, Any]]:
        if not self.is_configured():
            return []
        root = self._require_root()
        db = self._index_db()
        if sync:
            db.sync_atlas_root(root)
        return db.query_atlas_cards(
            root,
            category=category,
            query=query,
            stage=stage,
            tag=tag,
            pinned_only=pinned_only,
            limit=limit,
            compact=False,
        )

    def export_cards_zip(self, card_ids: list[str] | None, zip_path: str | Path) -> Path:
        self.ensure_initialized()
        zp = Path(zip_path)
        zp.parent.mkdir(parents=True, exist_ok=True)
        wanted = set(card_ids) if card_ids else {it["id"] for it in self.build_compact_index()}
        manifest = self._load_manifest()
        with zipfile.ZipFile(zp, "w", compression=zipfile.ZIP_DEFLATED) as zf:
            zf.writestr("categories.json", json.dumps(manifest.get("categories") or [], ensure_ascii=False, indent=2))
            for cid in sorted(wanted):
                cdir = self._card_dir(cid)
                if not cdir.is_dir():
                    continue
                for f in cdir.rglob("*"):
                    if f.is_file():
                        arc = Path("cards") / cdir.name / f.relative_to(cdir)
                        zf.write(f, arcname=str(arc).replace("\\", "/"))
        return zp

    def import_cards_zip(self, zip_path: str | Path) -> int:
        self.ensure_initialized()
        zp = Path(zip_path)
        if not zp.is_file():
            raise FileNotFoundError(f"图鉴压缩包不存在: {zp}")
        imported_ids: list[str] = []
        with zipfile.ZipFile(zp, "r") as zf:
            if "categories.json" in zf.namelist():
                try:
                    extra_cats = json.loads(zf.read("categories.json").decode("utf-8"))
                    for cat in extra_cats or []:
                        if isinstance(cat, dict) and cat.get("name"):
                            self.add_category(
                                cat["name"],
                                cat_id=str(cat.get("id") or ""),
                                icon=str(cat.get("icon") or "📌"),
                                description=str(cat.get("description") or ""),
                            )
                except Exception:
                    pass
            cards_root = self._cards_root().resolve()
            for info in zf.infolist():
                if info.is_dir():
                    continue
                # Reject zip symlink entries (Unix mode S_IFLNK = 0o120000)
                if ((info.external_attr >> 16) & 0o170000) == 0o120000:
                    continue
                raw_name = str(info.filename or "")
                if not raw_name or "\x00" in raw_name:
                    continue
                if raw_name.startswith(("/", "\\")) or ":" in raw_name.split("/")[0].split("\\")[0]:
                    continue
                norm_name = raw_name.replace("\\", "/")
                parts = [pt for pt in norm_name.split("/") if pt not in ("", ".")]
                if ".." in parts:
                    continue
                if len(parts) < 3 or parts[0] != "cards":
                    continue
                card_id = _safe_slug(parts[1], "card")
                sub_rel = Path(*parts[2:])
                target = (cards_root / card_id / sub_rel).resolve()
                # Zip-slip guard
                if cards_root not in target.parents:
                    continue
                target.parent.mkdir(parents=True, exist_ok=True)
                with zf.open(info, "r") as src_f, open(target, "wb") as dst_f:
                    shutil.copyfileobj(src_f, dst_f)
                if card_id not in imported_ids:
                    imported_ids.append(card_id)
        self.rebuild_index()
        return len(imported_ids)
