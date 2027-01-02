# -*- coding: utf-8 -*-
"""
models/tutorial_catalog_model.py — FlowCue「使用教程」录屏目录与云端鉴权模型。

架构（Cloudflare R2 私有存储 + Cloudflare Worker 鉴权与签名流媒体）：
  - 客户端代码与安装包内**不包含**任何密码、密钥或视频链接。
  - 锁定状态下仅展示本地离线目录骨架（标题、简介、板块、主次分层、时长、7天自动过期「🆕 新」标）。
  - 输入正确教程密码后，向 Worker `POST /api/login` 换取 12 小时内存会话 Token，
    再调用 `GET /api/catalog` 获取最新目录与 **2 小时有效** 的签名视频流链接，供软件内置播放器直接播放。
  - 会话 Token 与签名链接仅保存在当前进程内存中，关闭软件即清空，绝不落盘。
  - 官方目录完全只读，客户端不提供新增、编辑或删除入口。
"""
from __future__ import annotations

import json
import re
import sys
import time
import uuid
from datetime import date, datetime
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, urlparse

import requests

DEFAULT_NEW_BADGE_DAYS = 7
DEFAULT_LINK_TTL_SEC = 2 * 3600

# Cloudflare Worker 入口地址（仅公开接口地址，不包含密码与私有视频位置）
TUTORIAL_WORKER_URL = "https://flowcue-tutorials.dedeyu.workers.dev"
TUTORIAL_PASSWORD_HINT = "合订书全拼+2年"

# 进程内会话状态（只保存在内存中，关闭软件即失效，绝不落盘；使用教程与技能包共享同一密码会话）
_SESSIONS: dict[str, dict[str, Any]] = {}


def get_shared_session(worker_url: str) -> dict[str, Any] | None:
    """获取指定 Worker 地址当前进程内有效的共享会话（过期自动清理）。"""
    key = (worker_url or TUTORIAL_WORKER_URL).strip().rstrip("/")
    ent = _SESSIONS.get(key)
    if not ent:
        return None
    if time.time() >= float(ent.get("expires_at") or 0):
        _SESSIONS.pop(key, None)
        return None
    return ent


def set_shared_session(
    worker_url: str,
    token: str,
    expires_in: int,
    extra: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """写入或更新当前进程内的共享会话（仅存内存）。"""
    key = (worker_url or TUTORIAL_WORKER_URL).strip().rstrip("/")
    existing = _SESSIONS.get(key)
    ent: dict[str, Any] = dict(existing) if isinstance(existing, dict) else {}
    ent["token"] = str(token or "").strip()
    ent["expires_at"] = time.time() + max(60, int(expires_in or 12 * 3600))
    if isinstance(extra, dict):
        ent.update(extra)
    _SESSIONS[key] = ent
    return ent


def clear_shared_session(worker_url: str) -> None:
    """清空指定 Worker 地址的共享会话。"""
    key = (worker_url or TUTORIAL_WORKER_URL).strip().rstrip("/")
    _SESSIONS.pop(key, None)

SECTION_DEFS: list[dict[str, Any]] = [
    {
        "id": "must_watch",
        "title": "基础必看",
        "emoji": "🔥",
        "subtitle": "核心原理、基础设置、插件连接与浏览器多开管理（新手请先看完）",
        "has_priority_groups": False,
    },
    {
        "id": "talking_head",
        "title": "制作口播视频",
        "emoji": "🎙️",
        "subtitle": "从文案导入、全局托管批量生成到 Reels 成片与快速审核、合拍合成",
        "has_priority_groups": True,
    },
    {
        "id": "story_video",
        "title": "制作故事视频",
        "emoji": "🎬",
        "subtitle": "参考拆解、资产图批量生成、双引擎成片及算力池、音乐库、图鉴沉淀",
        "has_priority_groups": True,
    },
]

SECTION_MAP: dict[str, dict[str, Any]] = {s["id"]: s for s in SECTION_DEFS}
VALID_SECTIONS = tuple(s["id"] for s in SECTION_DEFS)

PRIORITY_LABELS: dict[str, str] = {
    "required": "必看",
    "primary": "主要",
    "secondary": "次要",
}

# 离线目录骨架兜底（不包含任何视频地址或密码）
BUILTIN_SKELETON_ITEMS: list[dict[str, Any]] = [
    {"id": "mw_01_software_intro", "section": "must_watch", "priority": "required", "order": 1, "title": "【FlowCue说明】软件介绍", "description": "了解 FlowCue 整体功能模块、界面布局、核心工作流与使用前的整体认识（新手必看）。", "published_at": "2026-12-30", "new_days": 7, "duration": "21:24", "tags": ["必看录屏"], "has_video": True},
    {"id": "mw_02_install_and_update", "section": "must_watch", "priority": "required", "order": 2, "title": "【FlowCue说明】安装与更新", "description": "演示 FlowCue 客户端安装、在线更新、必要运行组件配置以及浏览器插件同步刷新。", "published_at": "2026-12-30", "new_days": 7, "duration": "08:47", "tags": ["必看录屏"], "has_video": True},
    {"id": "mw_03_path_settings", "section": "must_watch", "priority": "required", "order": 3, "title": "【FlowCue说明】路径设置", "description": "讲解工作区根目录、成片输出目录、下载归档目录及各项目文件夹的路径设置规范。", "published_at": "2026-12-30", "new_days": 7, "duration": "11:31", "tags": ["必看录屏"], "has_video": True},
    {"id": "mw_04_ai_settings", "section": "must_watch", "priority": "required", "order": 4, "title": "【FlowCue说明】AI设置", "description": "演示 AI 模型与思考深度配置、分环节路由、技能绑定及并发执行策略设置方法。", "published_at": "2026-12-30", "new_days": 7, "duration": "07:33", "tags": ["必看录屏"], "has_video": True},
    {"id": "mw_05_browser_manager", "section": "must_watch", "priority": "required", "order": 5, "title": "【FlowCue说明】浏览器管理", "description": "讲解浏览器多开分身创建、账号分组管理、分屏停靠布局、连接识别与额度监控。", "published_at": "2026-12-30", "new_days": 7, "duration": "20:04", "tags": ["必看录屏"], "has_video": True},
    {"id": "th_00_settings_must_watch", "section": "talking_head", "priority": "primary", "order": 6, "title": "【口播】设置必看", "description": "口播视频制作前的必看基础设置，涵盖口播规则、提示词模板、运镜预设与工作区参数配置。", "published_at": "2027-01-02", "new_days": 7, "duration": "27:28", "tags": ["必看录屏"], "has_video": True},
    {"id": "th_01_project_management", "section": "talking_head", "priority": "primary", "order": 7, "title": "【口播】01任务片段", "description": "完整演示口播项目的创建、表格/文案导入、智能断句拆分、任务片段配置与素材配图流程。", "published_at": "2027-01-02", "new_days": 7, "duration": "36:19", "tags": ["最新录屏"], "has_video": True},
    {"id": "th_02_global_hosted", "section": "talking_head", "priority": "primary", "order": 8, "title": "全局托管：全自动多浏览器批量生视频", "description": "掌握单窗口滚动并行池、手动开窗识别、任务自动分发、异常重试与完成后自动关窗。", "published_at": "", "new_days": 7, "duration": "", "tags": [], "has_video": False},
    {"id": "th_03_batch_reels", "section": "talking_head", "priority": "primary", "order": 9, "title": "批量 Reels：字幕对齐、标题卡与成片导出", "description": "演示口播素材批量合成 Reels、自动字幕样式配置、片头标题卡叠加及一键导出。", "published_at": "", "new_days": 7, "duration": "", "tags": [], "has_video": False},
    {"id": "th_04_quick_review", "section": "talking_head", "priority": "secondary", "order": 10, "title": "快速审核：高速预览筛选与一键返修", "description": "使用快捷键批量浏览生成结果，快速标记通过/返修/待定并联动项目回炉重做。", "published_at": "", "new_days": 7, "duration": "", "tags": [], "has_video": False},
    {"id": "th_05_duet_composer", "section": "talking_head", "priority": "secondary", "order": 11, "title": "制作合成：爆款原视频防重与人物合拍成片", "description": "使用原视频库首帧指纹查重、人物反应视频匹配与 AI 智能合拍合成完整成片。", "published_at": "", "new_days": 7, "duration": "", "tags": [], "has_video": False},
    {"id": "th_06_batch_generate", "section": "talking_head", "priority": "secondary", "order": 12, "title": "批量生成：单图/批处理快速生视频", "description": "适合轻量批处理任务，演示快速导入提示词与预设并批量派发到 Flow 生成。", "published_at": "", "new_days": 7, "duration": "", "tags": [], "has_video": False},
    {"id": "st_01_story_pipeline", "section": "story_video", "priority": "primary", "order": 13, "title": "故事视频全流程：参考拆解与分镜编排", "description": "演示从参考视频拆解、爆款剧本改编到分镜提示词编排与任务初始化的完整主线。", "published_at": "", "new_days": 7, "duration": "", "tags": [], "has_video": False},
    {"id": "st_02_auto_image", "section": "story_video", "priority": "primary", "order": 14, "title": "全自动生图：角色与场景资产图批量生成", "description": "使用 ChatGPT + Flow 多账号波次出图，快速完成角色、场景与关键帧资产图与审图精修。", "published_at": "2026-12-31", "new_days": 7, "duration": "47:21", "tags": ["最新录屏"], "has_video": True},
    {"id": "st_03_story_engines", "section": "story_video", "priority": "primary", "order": 15, "title": "故事多引擎视频生成与审核剪辑成片", "description": "讲解故事分段双引擎视频生成调度、审片返修以及最终配乐剪辑合成导出。", "published_at": "", "new_days": 7, "duration": "", "tags": [], "has_video": False},
    {"id": "st_04_colab_compute", "section": "story_video", "priority": "secondary", "order": 16, "title": "Colab 算力池：GPU 节点部署与任务调度", "description": "配置 Google Colab 多节点 GPU 桥接、查看健康探针状态并向算力池自动派发渲染任务。", "published_at": "", "new_days": 7, "duration": "", "tags": [], "has_video": False},
    {"id": "st_05_music_library", "section": "story_video", "priority": "secondary", "order": 17, "title": "音乐与配乐库：Gemini 网页纯音乐生成与配乐", "description": "介绍配乐库标签分类管理，以及使用 Gemini 网页版全局托管批量生成纯音乐并自动入库。", "published_at": "", "new_days": 7, "duration": "", "tags": [], "has_video": False},
    {"id": "st_06_creative_atlas", "section": "story_video", "priority": "secondary", "order": 18, "title": "创作图鉴：沉淀运镜、服设与爆款配方", "description": "将优秀运镜、光影服设与剧情结构提炼为可复用的图鉴卡片，供故事项目一键套用。", "published_at": "", "new_days": 7, "duration": "", "tags": [], "has_video": False},
]

_DRIVE_FILE_D_RE = re.compile(r"/file/d/([A-Za-z0-9_-]{10,})")
_DRIVE_ID_RE = re.compile(r"^[A-Za-z0-9_-]{10,}$")


def _extract_drive_file_id(url: str) -> str:
    try:
        parsed = urlparse(url)
    except Exception:
        return ""
    host = (parsed.hostname or "").lower()
    if "drive.google.com" not in host and "docs.google.com" not in host:
        return ""
    m = _DRIVE_FILE_D_RE.search(parsed.path or "")
    if m:
        return m.group(1)
    qs = parse_qs(parsed.query or "")
    for key in ("id", "fileid"):
        vals = qs.get(key) or []
        if vals and _DRIVE_ID_RE.match(vals[0].strip()):
            return vals[0].strip()
    return ""


def normalize_tutorial_url(raw_url: str) -> dict[str, str]:
    """校验并规范化外部视频链接（仅允许 http/https 协议）。"""
    text = str(raw_url or "").strip()
    if not text:
        return {"ok": "1", "raw_url": "", "view_url": "", "preview_url": "", "drive_file_id": "", "error": ""}
    try:
        parsed = urlparse(text)
    except Exception:
        return {"ok": "0", "raw_url": text, "view_url": "", "preview_url": "", "drive_file_id": "", "error": "链接格式无效"}
    scheme = (parsed.scheme or "").lower()
    if scheme not in ("http", "https") or not parsed.netloc:
        return {"ok": "0", "raw_url": text, "view_url": "", "preview_url": "", "drive_file_id": "", "error": "仅支持 http:// 或 https:// 链接"}
    file_id = _extract_drive_file_id(text)
    if file_id:
        return {
            "ok": "1",
            "raw_url": text,
            "view_url": f"https://drive.google.com/file/d/{file_id}/view",
            "preview_url": f"https://drive.google.com/file/d/{file_id}/preview",
            "drive_file_id": file_id,
            "error": "",
        }
    return {"ok": "1", "raw_url": text, "view_url": text, "preview_url": text, "drive_file_id": "", "error": ""}


def _parse_iso_date(val: Any) -> date | None:
    s = str(val or "").strip()
    if not s:
        return None
    s = s[:10]
    try:
        return datetime.strptime(s, "%Y-%m-%d").date()
    except Exception:
        return None


def is_tutorial_new(item: dict[str, Any], today: date | None = None) -> tuple[bool, int]:
    """判断教程是否处于「🆕 新」有效期内（published_at 起 7 天内有效，第 8 天自动取消）。"""
    pub = _parse_iso_date(item.get("published_at"))
    if pub is None:
        return (False, 0)
    try:
        new_days = max(0, int(item.get("new_days", DEFAULT_NEW_BADGE_DAYS)))
    except Exception:
        new_days = DEFAULT_NEW_BADGE_DAYS
    if new_days <= 0:
        return (False, 0)
    cur = today if today is not None else date.today()
    delta = (cur - pub).days
    if delta < 0:
        return (True, new_days)
    if delta < new_days:
        return (True, new_days - delta)
    if delta == new_days:
        return (True, 1)
    return (False, 0)


def build_display_tags(item: dict[str, Any], today: date | None = None) -> list[dict[str, str]]:
    """生成用于 UI 展示的标签列表（含自动过期「新」标签与板块/主次标签）。"""
    tags: list[dict[str, str]] = []
    is_new, rem = is_tutorial_new(item, today=today)
    if is_new:
        tags.append({
            "kind": "new",
            "label": "🆕 新",
            "title": f"新上线教程（剩余 {rem} 天自动取消）",
        })
    sec = str(item.get("section") or "must_watch")
    prio = str(item.get("priority") or ("required" if sec == "must_watch" else "primary"))
    if sec == "must_watch":
        tags.append({"kind": "required", "label": "🔥 必看", "title": "基础必看"})
    elif sec == "talking_head":
        if prio == "secondary":
            tags.append({"kind": "th_secondary", "label": "口播 · 次要", "title": "制作口播视频 · 次要功能"})
        else:
            tags.append({"kind": "th_primary", "label": "口播 · 主要", "title": "制作口播视频 · 主要流程"})
    elif sec == "story_video":
        if prio == "secondary":
            tags.append({"kind": "st_secondary", "label": "故事 · 次要", "title": "制作故事视频 · 次要功能"})
        else:
            tags.append({"kind": "st_primary", "label": "故事 · 主要", "title": "制作故事视频 · 主要流程"})
    for extra in (item.get("tags") or []):
        et = str(extra or "").strip()
        if et and all(t["label"] != et for t in tags):
            tags.append({"kind": "custom", "label": et, "title": et})
    return tags


def resolve_bundled_catalog_path() -> Path:
    """定位内置 tutorials_catalog.json（兼容源码目录与 PyInstaller 打包目录）。"""
    candidates: list[Path] = []
    if getattr(sys, "frozen", False):
        meipass = getattr(sys, "_MEIPASS", None)
        if meipass:
            candidates.append(Path(meipass) / "assets" / "tutorials_catalog.json")
        exe_dir = Path(sys.executable).resolve().parent
        candidates.append(exe_dir / "_internal" / "assets" / "tutorials_catalog.json")
        candidates.append(exe_dir / "assets" / "tutorials_catalog.json")
    here = Path(__file__).resolve().parent.parent
    candidates.append(here / "assets" / "tutorials_catalog.json")
    for p in candidates:
        if p.is_file():
            return p
    return candidates[-1]


def _normalize_item(
    raw: dict[str, Any],
    *,
    today: date | None = None,
    server_item: dict[str, Any] | None = None,
) -> dict[str, Any]:
    merged_raw = dict(raw)
    if server_item:
        for k, v in server_item.items():
            if v is not None and (k != "description" or str(v).strip()):
                merged_raw[k] = v

    item_id = str(merged_raw.get("id") or "").strip() or f"tut_{uuid.uuid4().hex[:8]}"
    sec = str(merged_raw.get("section") or "must_watch").strip()
    if sec not in VALID_SECTIONS:
        sec = "must_watch"
    prio = str(merged_raw.get("priority") or "").strip()
    if sec == "must_watch":
        prio = "required"
    elif prio not in ("primary", "secondary"):
        prio = "primary"

    raw_stream = str((server_item or {}).get("stream_url") or merged_raw.get("stream_url") or "").strip()
    norm_stream = normalize_tutorial_url(raw_stream) if raw_stream else {"ok": "1", "view_url": ""}
    stream_url = norm_stream["view_url"] if norm_stream.get("ok") == "1" else ""

    if server_item is not None:
        has_video = bool(stream_url or merged_raw.get("has_video"))
    else:
        has_video = bool(merged_raw.get("has_video") or stream_url)

    try:
        order = int(merged_raw.get("order", 999))
    except Exception:
        order = 999
    try:
        new_days = max(0, int(merged_raw.get("new_days", DEFAULT_NEW_BADGE_DAYS)))
    except Exception:
        new_days = DEFAULT_NEW_BADGE_DAYS

    raw_tags = merged_raw.get("tags") or []
    clean_tags = [str(t).strip() for t in raw_tags if str(t or "").strip()]

    out: dict[str, Any] = {
        "id": item_id,
        "title": str(merged_raw.get("title") or "").strip() or "未命名教程",
        "description": str(merged_raw.get("description") or "").strip(),
        "section": sec,
        "priority": prio,
        "order": order,
        "stream_url": stream_url,
        "view_url": stream_url,
        "drive_url": "",
        "preview_url": "",
        "drive_file_id": "",
        "published_at": str(merged_raw.get("published_at") or "").strip()[:10],
        "new_days": new_days,
        "duration": str(merged_raw.get("duration") or "").strip(),
        "tags": clean_tags,
        "is_user_override": False,
        "is_custom": False,
    }
    is_new, rem = is_tutorial_new(out, today=today)
    out["is_new"] = is_new
    out["new_remaining_days"] = rem
    out["display_tags"] = build_display_tags(out, today=today)
    out["has_video"] = has_video
    out["locked"] = bool(has_video and not stream_url)
    return out


class TutorialCatalogModel:
    """只读官方使用教程目录（通过 Cloudflare Worker 鉴权拉取 2 小时签名视频流）。"""

    def __init__(
        self,
        workspace_dir: str | Path | None = None,
        *,
        bundled_path: str | Path | None = None,
        worker_url: str | None = None,
        session: Any | None = None,
    ) -> None:
        self.workspace_dir = Path(workspace_dir) if workspace_dir else None
        self.bundled_path = Path(bundled_path) if bundled_path else resolve_bundled_catalog_path()
        self.worker_url = (worker_url or TUTORIAL_WORKER_URL).strip().rstrip("/")
        self._http = session or requests
        self.user_path = None
        self.read_only = True
        self.password_hint = TUTORIAL_PASSWORD_HINT
        self.last_error = ""
        self.last_status_code = 0

        catalog = self._read_catalog_dict(self.bundled_path)
        items = catalog.get("items") if isinstance(catalog.get("items"), list) else None
        if items:
            self._skeleton_rows = [dict(r) for r in items if isinstance(r, dict)]
        else:
            self._skeleton_rows = [dict(r) for r in BUILTIN_SKELETON_ITEMS]

    @staticmethod
    def _read_catalog_dict(path: Path | None) -> dict[str, Any]:
        if path is None or not path.is_file():
            return {}
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except Exception:
            return {}
        return data if isinstance(data, dict) else {}

    def _session_entry(self) -> dict[str, Any] | None:
        return get_shared_session(self.worker_url)

    @property
    def is_unlocked(self) -> bool:
        return self._session_entry() is not None

    @property
    def link_ttl_sec(self) -> int:
        ent = self._session_entry()
        return int(ent.get("link_ttl_sec") or DEFAULT_LINK_TTL_SEC) if ent else DEFAULT_LINK_TTL_SEC

    @property
    def folder_url(self) -> str:
        return ""

    def _fetch_catalog_with_token(self, token: str) -> tuple[bool, dict[str, Any]]:
        try:
            resp = self._http.get(
                f"{self.worker_url}/api/catalog",
                headers={"Authorization": f"Bearer {token}"},
                timeout=20,
            )
        except Exception as exc:
            self.last_status_code = 0
            self.last_error = f"连接教程服务失败：{exc}"
            return False, {}

        self.last_status_code = int(getattr(resp, "status_code", 0) or 0)
        try:
            data = resp.json() if resp.content else {}
        except Exception:
            data = {}
        if self.last_status_code == 401:
            self.last_error = str((data or {}).get("error") or "登录状态已过期，请重新输入密码")
            return False, {}
        if self.last_status_code != 200 or not isinstance(data, dict) or not data.get("ok"):
            self.last_error = str((data or {}).get("error") or f"拉取教程目录失败（HTTP {self.last_status_code}）")
            return False, {}
        return True, data

    def unlock(self, password: str) -> bool:
        """向 Cloudflare Worker 验证密码，并仅在内存中缓存会话与 2 小时签名视频地址。"""
        self.last_error = ""
        self.last_status_code = 0
        pwd = str(password or "")
        if not pwd:
            self.last_error = "请输入教程密码"
            return False
        if not self.worker_url or "REPLACE_SUBDOMAIN" in self.worker_url:
            self.last_error = "教程服务地址尚未配置"
            return False

        try:
            resp = self._http.post(
                f"{self.worker_url}/api/login",
                json={"password": pwd},
                timeout=20,
            )
        except Exception as exc:
            self.last_error = f"连接教程验证服务失败：{exc}"
            return False
        finally:
            pwd = ""

        self.last_status_code = int(getattr(resp, "status_code", 0) or 0)
        try:
            data = resp.json() if resp.content else {}
        except Exception:
            data = {}
        if self.last_status_code != 200 or not isinstance(data, dict) or not data.get("ok"):
            self.last_error = str((data or {}).get("error") or f"验证失败（HTTP {self.last_status_code}）")
            return False

        token = str(data.get("token") or "").strip()
        if not token:
            self.last_error = "验证服务返回数据异常"
            return False
        expires_in = max(60, int(data.get("expires_in") or 12 * 3600))

        ok_cat, cat_data = self._fetch_catalog_with_token(token)
        if not ok_cat:
            return False

        items = [r for r in (cat_data.get("items") or []) if isinstance(r, dict) and str(r.get("id") or "").strip()]
        set_shared_session(
            self.worker_url,
            token,
            expires_in,
            extra={
                "link_ttl_sec": int(cat_data.get("link_ttl_sec") or DEFAULT_LINK_TTL_SEC),
                "fetched_at": time.time(),
                "items_by_id": {str(r["id"]).strip(): r for r in items},
            },
        )
        return True

    def refresh_catalog(self) -> bool:
        """在已解锁会话内重新拉取最新目录并续签 2 小时视频链接。"""
        ent = self._session_entry()
        if not ent:
            self.last_error = "请先输入教程密码解锁"
            self.last_status_code = 401
            return False
        ok_cat, cat_data = self._fetch_catalog_with_token(str(ent["token"]))
        if not ok_cat:
            if self.last_status_code == 401:
                self.lock()
            return False
        items = [r for r in (cat_data.get("items") or []) if isinstance(r, dict) and str(r.get("id") or "").strip()]
        ent["link_ttl_sec"] = int(cat_data.get("link_ttl_sec") or DEFAULT_LINK_TTL_SEC)
        ent["fetched_at"] = time.time()
        ent["items_by_id"] = {str(r["id"]).strip(): r for r in items}
        return True

    def lock(self) -> None:
        clear_shared_session(self.worker_url)
        self.last_error = ""
        self.last_status_code = 0

    def list_tutorials(
        self,
        *,
        section: str = "",
        priority: str = "",
        only_new: bool = False,
        query: str = "",
        today: date | None = None,
    ) -> list[dict[str, Any]]:
        ent = self._session_entry()
        server_map: dict[str, dict[str, Any]] = dict(ent.get("items_by_id") or {}) if ent else {}
        merged: dict[str, dict[str, Any]] = {}

        for row in self._skeleton_rows:
            if not isinstance(row, dict):
                continue
            iid = str(row.get("id") or "").strip()
            if not iid:
                continue
            merged[iid] = _normalize_item(row, today=today, server_item=server_map.get(iid))

        # 若云端新增了本地骨架中尚未收录的教程条目，自动并入显示
        for iid, srow in server_map.items():
            if iid not in merged:
                merged[iid] = _normalize_item(srow, today=today, server_item=srow)

        items = list(merged.values())
        sec_order = {sid: i for i, sid in enumerate(VALID_SECTIONS)}
        prio_order = {"required": 0, "primary": 0, "secondary": 1}
        items.sort(key=lambda x: (sec_order.get(x["section"], 9), prio_order.get(x["priority"], 9), int(x.get("order", 999)), x["title"]))

        q = str(query or "").strip().lower()
        out: list[dict[str, Any]] = []
        for it in items:
            if section and it["section"] != section:
                continue
            if priority and it["priority"] != priority:
                continue
            if only_new and not it["is_new"]:
                continue
            if q:
                hay = " ".join([
                    it["title"],
                    it["description"],
                    " ".join(it.get("tags") or []),
                    " ".join(t["label"] for t in (it.get("display_tags") or [])),
                ]).lower()
                if q not in hay:
                    continue
            out.append(it)
        return out

    def grouped_sections(
        self,
        *,
        section: str = "",
        priority: str = "",
        only_new: bool = False,
        query: str = "",
        today: date | None = None,
    ) -> list[dict[str, Any]]:
        items = self.list_tutorials(
            section=section,
            priority=priority,
            only_new=only_new,
            query=query,
            today=today,
        )
        groups: list[dict[str, Any]] = []
        for sdef in SECTION_DEFS:
            sid = sdef["id"]
            if section and sid != section:
                continue
            sec_items = [x for x in items if x["section"] == sid]
            if (query or only_new or priority) and not sec_items:
                continue
            if sdef["has_priority_groups"]:
                primary_items = [x for x in sec_items if x["priority"] != "secondary"]
                secondary_items = [x for x in sec_items if x["priority"] == "secondary"]
            else:
                primary_items = sec_items
                secondary_items = []
            groups.append({
                **sdef,
                "items": sec_items,
                "primary_items": primary_items,
                "secondary_items": secondary_items,
                "total_count": len(sec_items),
            })
        return groups

    def get_summary(self, *, today: date | None = None) -> dict[str, int]:
        all_items = self.list_tutorials(today=today)
        return {
            "total": len(all_items),
            "ready_count": sum(1 for x in all_items if x["has_video"]),
            "new_count": sum(1 for x in all_items if x["is_new"]),
            "must_watch_count": sum(1 for x in all_items if x["section"] == "must_watch"),
            "talking_head_count": sum(1 for x in all_items if x["section"] == "talking_head"),
            "story_video_count": sum(1 for x in all_items if x["section"] == "story_video"),
        }

    def upsert_user_tutorial(self, item: dict[str, Any], *, today: date | None = None) -> dict[str, Any]:
        raise PermissionError("使用教程目录由开发者统一维护，不支持在客户端内编辑或删除。")

    def delete_user_tutorial(self, item_id: str) -> bool:
        raise PermissionError("使用教程目录由开发者统一维护，不支持在客户端内编辑或删除。")
