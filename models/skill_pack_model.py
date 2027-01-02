# -*- coding: utf-8 -*-
"""
models/skill_pack_model.py — FlowCue「技能包」加密目录与安全下载/解压模型。

安全设计：
  - 客户端源码与安装包中**不包含**任何技能名称、技能内容、密码、密钥或私有地址。
  - 与「使用教程」共用同一个进程内密码会话（仅存内存，关闭软件即清空，绝不落盘）。
  - 解锁后通过 Cloudflare Worker `GET /api/skills/catalog` 获取 2 小时有效签名下载链接。
  - 解压安装前逐项校验 ZIP 成员路径，严格拦截 Zip Slip（绝对路径、盘符、`..` 穿越）。
"""
from __future__ import annotations

import os
import tempfile
import time
import zipfile
from pathlib import Path, PurePosixPath
from typing import Any, Callable
from urllib.parse import urlparse

import requests

from models.tutorial_catalog_model import (
    DEFAULT_LINK_TTL_SEC,
    TUTORIAL_PASSWORD_HINT,
    TUTORIAL_WORKER_URL,
    clear_shared_session,
    get_shared_session,
    set_shared_session,
)

SKILL_PACK_WARNING_TITLE = "⚠️ 严正保密声明 · 严禁公开传播"
SKILL_PACK_WARNING_TEXT = (
    "该技能包严禁公开，严禁发送给本分无关的人员。技能包中，融合了外邦购买的教程，"
    "所以不允许直接公开。注：不允许直接公开，是指不允许直接发布到公共网络上，"
    "比如GitHub，Youtube，或者放在谷歌云端，没有设置权限的情况下，把链接公开发布到网络上。"
)


def get_default_install_dir() -> Path:
    """获取默认 Antigravity 全局技能安装目录（与 AI 设置保持一致）。"""
    try:
        from models.agy_config import resolve_skills_dir

        return Path(resolve_skills_dir())
    except Exception:
        return Path.home() / ".gemini" / "config" / "skills"


def _validate_http_url(url: str) -> str:
    text = str(url or "").strip()
    parsed = urlparse(text)
    if (parsed.scheme or "").lower() not in ("http", "https") or not parsed.netloc:
        raise ValueError("下载链接无效或已失效，请点击刷新重试")
    return text


def _is_safe_member_name(name: str) -> tuple[bool, str]:
    raw = str(name or "").replace("\\", "/")
    if not raw or "\x00" in raw:
        return False, "压缩包包含非法文件名"
    if raw.startswith("/") or raw.startswith("//"):
        return False, f"压缩包包含绝对路径: {raw}"
    if len(raw) >= 2 and raw[1] == ":" and raw[0].isalpha():
        return False, f"压缩包包含盘符路径: {raw}"
    parts = PurePosixPath(raw).parts
    if any(p == ".." for p in parts):
        return False, f"压缩包包含目录穿越路径: {raw}"
    return True, raw


class SkillPackModel:
    """Cloudflare R2 + Worker 保护的团队技能包目录与下载安装管理器。"""

    def __init__(
        self,
        *,
        worker_url: str | None = None,
        session: Any | None = None,
    ) -> None:
        self.worker_url = (worker_url or TUTORIAL_WORKER_URL).strip().rstrip("/")
        self._http = session or requests
        self.password_hint = TUTORIAL_PASSWORD_HINT
        self.last_error = ""
        self.last_status_code = 0

    def _session_entry(self) -> dict[str, Any] | None:
        return get_shared_session(self.worker_url)

    @property
    def is_unlocked(self) -> bool:
        return self._session_entry() is not None

    @property
    def is_catalog_loaded(self) -> bool:
        ent = self._session_entry()
        return bool(ent and isinstance(ent.get("skills_catalog"), dict))

    def unlock(self, password: str) -> bool:
        """向 Worker 验证密码（与使用教程同密），建立共享内存会话并拉取技能包目录。"""
        self.last_error = ""
        self.last_status_code = 0
        pwd = str(password or "")
        if not pwd:
            self.last_error = "请输入访问密码"
            return False
        if not self.worker_url or "REPLACE_SUBDOMAIN" in self.worker_url:
            self.last_error = "技能包服务地址尚未配置"
            return False

        try:
            resp = self._http.post(
                f"{self.worker_url}/api/login",
                json={"password": pwd},
                timeout=20,
            )
        except Exception as exc:
            self.last_error = f"连接验证服务失败：{exc}"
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
        set_shared_session(self.worker_url, token, expires_in)

        if not self.refresh_catalog():
            return False
        return True

    def refresh_catalog(self) -> bool:
        """在已解锁会话内拉取或续签技能包目录及 2 小时下载链接。"""
        ent = self._session_entry()
        if not ent:
            self.last_status_code = 401
            self.last_error = "请先输入密码解锁"
            return False

        try:
            resp = self._http.get(
                f"{self.worker_url}/api/skills/catalog",
                headers={"Authorization": f"Bearer {ent['token']}"},
                timeout=20,
            )
        except Exception as exc:
            self.last_status_code = 0
            self.last_error = f"连接技能包服务失败：{exc}"
            return False

        self.last_status_code = int(getattr(resp, "status_code", 0) or 0)
        try:
            data = resp.json() if resp.content else {}
        except Exception:
            data = {}
        if self.last_status_code == 401:
            self.last_error = str((data or {}).get("error") or "登录状态已过期，请重新输入密码")
            self.lock()
            return False
        if self.last_status_code != 200 or not isinstance(data, dict) or not data.get("ok"):
            self.last_error = str((data or {}).get("error") or f"拉取技能包目录失败（HTTP {self.last_status_code}）")
            return False

        raw_items = data.get("items") or []
        items = [dict(r) for r in raw_items if isinstance(r, dict) and str(r.get("id") or "").strip()]
        items.sort(key=lambda x: (int(x.get("order", 999)), str(x.get("title") or "")))
        categories = [dict(c) for c in (data.get("categories") or []) if isinstance(c, dict) and c.get("id")]

        ent["skills_catalog"] = {
            "updated_at": str(data.get("updated_at") or ""),
            "total_count": int(data.get("total_count") or len(items)),
            "bundle_filename": str(data.get("bundle_filename") or "FlowCue-All-Skills.zip"),
            "bundle_size_bytes": int(data.get("bundle_size_bytes") or 0),
            "bundle_download_url": str(data.get("bundle_download_url") or ""),
            "link_ttl_sec": int(data.get("link_ttl_sec") or DEFAULT_LINK_TTL_SEC),
            "categories": categories,
            "items": items,
            "fetched_at": time.time(),
        }
        self.last_error = ""
        return True

    def ensure_catalog_loaded(self) -> bool:
        """若已在「使用教程」解锁但尚未拉取技能包目录，自动加载。"""
        if not self.is_unlocked:
            return False
        if self.is_catalog_loaded:
            return True
        return self.refresh_catalog()

    def lock(self) -> None:
        clear_shared_session(self.worker_url)
        self.last_error = ""
        self.last_status_code = 0

    def get_catalog_snapshot(
        self,
        *,
        category: str = "",
        query: str = "",
        install_dir: str | Path | None = None,
    ) -> dict[str, Any]:
        target_dir = Path(install_dir) if install_dir else get_default_install_dir()
        ent = self._session_entry()
        base: dict[str, Any] = {
            "ok": True,
            "unlocked": bool(ent),
            "password_hint": self.password_hint,
            "warning_title": SKILL_PACK_WARNING_TITLE,
            "warning_text": SKILL_PACK_WARNING_TEXT,
            "default_install_dir": str(target_dir),
            "updated_at": "",
            "total_count": 0,
            "bundle_filename": "FlowCue-All-Skills.zip",
            "bundle_size_bytes": 0,
            "bundle_download_url": "",
            "link_ttl_sec": DEFAULT_LINK_TTL_SEC,
            "categories": [],
            "items": [],
        }
        if not ent:
            return base
        cat_data = ent.get("skills_catalog")
        if not isinstance(cat_data, dict):
            return base

        cat_filter = str(category or "").strip()
        q = str(query or "").strip().lower()
        out_items: list[dict[str, Any]] = []
        for raw in cat_data.get("items") or []:
            if not isinstance(raw, dict):
                continue
            it = dict(raw)
            folder = str(it.get("folder_name") or "").strip()
            it["installed"] = bool(folder and (target_dir / folder / "SKILL.md").is_file())
            if cat_filter and str(it.get("category") or "") != cat_filter:
                continue
            if q:
                hay = f"{it.get('title', '')} {folder} {it.get('description', '')}".lower()
                if q not in hay:
                    continue
            out_items.append(it)

        base.update({
            "updated_at": str(cat_data.get("updated_at") or ""),
            "total_count": int(cat_data.get("total_count") or len(cat_data.get("items") or [])),
            "bundle_filename": str(cat_data.get("bundle_filename") or "FlowCue-All-Skills.zip"),
            "bundle_size_bytes": int(cat_data.get("bundle_size_bytes") or 0),
            "bundle_download_url": str(cat_data.get("bundle_download_url") or ""),
            "link_ttl_sec": int(cat_data.get("link_ttl_sec") or DEFAULT_LINK_TTL_SEC),
            "categories": list(cat_data.get("categories") or []),
            "items": out_items,
        })
        return base

    def find_item(self, skill_id: str) -> dict[str, Any] | None:
        ent = self._session_entry()
        if not ent or not isinstance(ent.get("skills_catalog"), dict):
            return None
        sid = str(skill_id or "").strip()
        for raw in ent["skills_catalog"].get("items") or []:
            if isinstance(raw, dict) and str(raw.get("id") or "").strip() == sid:
                return dict(raw)
        return None

    def get_bundle_info(self) -> dict[str, Any]:
        ent = self._session_entry()
        if not ent or not isinstance(ent.get("skills_catalog"), dict):
            return {"download_url": "", "filename": "FlowCue-All-Skills.zip", "size_bytes": 0}
        cd = ent["skills_catalog"]
        return {
            "download_url": str(cd.get("bundle_download_url") or ""),
            "filename": str(cd.get("bundle_filename") or "FlowCue-All-Skills.zip"),
            "size_bytes": int(cd.get("bundle_size_bytes") or 0),
        }

    def download_zip_to_path(
        self,
        download_url: str,
        dest_path: str | Path,
        *,
        progress_cb: Callable[[int, int], None] | None = None,
    ) -> Path:
        url = _validate_http_url(download_url)
        dest = Path(dest_path)
        dest.parent.mkdir(parents=True, exist_ok=True)
        part = dest.with_name(dest.name + ".part")
        try:
            with self._http.get(url, stream=True, timeout=60) as resp:
                code = int(getattr(resp, "status_code", 0) or 0)
                if code == 403:
                    raise PermissionError("下载链接已过期或无权限，请点击「刷新列表」续签后重试")
                if code != 200:
                    raise RuntimeError(f"下载失败（HTTP {code}）")
                total = 0
                try:
                    total = int(resp.headers.get("content-length") or 0)
                except Exception:
                    total = 0
                downloaded = 0
                with open(part, "wb") as fh:
                    for chunk in resp.iter_content(chunk_size=65536):
                        if not chunk:
                            continue
                        fh.write(chunk)
                        downloaded += len(chunk)
                        if progress_cb:
                            progress_cb(downloaded, total)
            if part.stat().st_size == 0:
                raise RuntimeError("下载的压缩包为空")
            os.replace(part, dest)
            return dest
        except Exception:
            try:
                part.unlink(missing_ok=True)
            except Exception:
                pass
            raise

    def download_and_extract(
        self,
        download_url: str,
        target_dir: str | Path,
        *,
        progress_cb: Callable[[int, int], None] | None = None,
    ) -> dict[str, Any]:
        dest_root = Path(target_dir)
        dest_root.mkdir(parents=True, exist_ok=True)
        resolved_root = dest_root.resolve()

        fd, tmp_name = tempfile.mkstemp(prefix="fc_skill_", suffix=".zip")
        os.close(fd)
        tmp_zip = Path(tmp_name)
        try:
            self.download_zip_to_path(download_url, tmp_zip, progress_cb=progress_cb)
            if not zipfile.is_zipfile(tmp_zip):
                raise ValueError("下载的文件不是有效的 ZIP 压缩包")

            folders: set[str] = set()
            file_count = 0
            with zipfile.ZipFile(tmp_zip, "r") as zf:
                infos = zf.infolist()
                # 第一遍：全量安全校验（拦截 Zip Slip）
                for info in infos:
                    ok, clean_name = _is_safe_member_name(info.filename)
                    if not ok:
                        raise ValueError(clean_name)
                    target_path = (resolved_root / clean_name).resolve()
                    try:
                        target_path.relative_to(resolved_root)
                    except ValueError as exc:
                        raise ValueError(f"压缩包路径越界: {clean_name}") from exc

                # 第二遍：安全解压
                for info in infos:
                    clean_name = info.filename.replace("\\", "/")
                    parts = PurePosixPath(clean_name).parts
                    if parts:
                        folders.add(parts[0])
                    if info.is_dir():
                        (resolved_root / clean_name).mkdir(parents=True, exist_ok=True)
                        continue
                    out_file = (resolved_root / clean_name).resolve()
                    out_file.parent.mkdir(parents=True, exist_ok=True)
                    with zf.open(info, "r") as src_f, open(out_file, "wb") as dst_f:
                        while True:
                            buf = src_f.read(65536)
                            if not buf:
                                break
                            dst_f.write(buf)
                    file_count += 1

            return {
                "ok": True,
                "target_dir": str(resolved_root),
                "folders": sorted(folders),
                "file_count": file_count,
            }
        finally:
            try:
                tmp_zip.unlink(missing_ok=True)
            except Exception:
                pass
