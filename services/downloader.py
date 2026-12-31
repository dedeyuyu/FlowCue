# -*- coding: utf-8 -*-
import inspect
import io
import json
import os
import re
import shutil
import sys
import tempfile
import time
import urllib.parse
from pathlib import Path
from typing import Callable, Optional

import gdown
import requests
if os.environ.get("FLOWCUE_HEADLESS") == "1" and "PyQt6" not in sys.modules:
    class QThread:  # type: ignore[no-redef]
        def __init__(self, parent=None):
            pass
    def pyqtSignal(*_args, **_kwargs):  # type: ignore[no-redef]
        return None
else:
    from PyQt6.QtCore import QThread, pyqtSignal

SUPPORTED_LOCAL_IMAGE_EXTENSIONS = (".jpg", ".jpeg", ".png", ".webp", ".gif")
_WIN_DRIVE_PATH_RE = re.compile(r"^[A-Za-z]:[\\/]")
_SURROUNDING_QUOTES = "\"'“”‘’"
_BROWSER_USER_AGENT = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
    "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"
)
_GOOGLE_AUTH_COOKIE_NAMES = frozenset({
    "SID",
    "HSID",
    "SSID",
    "APISID",
    "SAPISID",
    "OSID",
    "__Secure-OSID",
    "__Secure-1PSID",
    "__Secure-3PSID",
    "__Secure-1PAPISID",
    "__Secure-3PAPISID",
    "__Secure-1PSIDTS",
    "__Secure-3PSIDTS",
})
_JS_ESCAPE_RE = re.compile(r"\\(x[0-9a-fA-F]{2}|u[0-9a-fA-F]{4}|['\"\\/bfnrt])")


class GDriveAuthRequiredError(RuntimeError):
    """Raised when Google Drive requires account sign-in or explicit access permission."""


class GDriveQuotaExceededError(RuntimeError):
    """Raised when Google Drive rate-limits or exceeds download quota for a file."""


def _strip_wrapping_quotes(text: str) -> str:
    s = str(text or "").strip()
    while len(s) >= 2 and s[0] in _SURROUNDING_QUOTES and s[-1] in _SURROUNDING_QUOTES:
        s = s[1:-1].strip()
    return s


def is_unc_or_device_path(raw: str) -> bool:
    s = _strip_wrapping_quotes(raw)
    if not s:
        return False
    low = s.lower()
    if low.startswith("file://"):
        parsed = urllib.parse.urlparse(s)
        if parsed.netloc and parsed.netloc.lower() not in ("", "localhost"):
            return True
    if s.startswith("\\\\") or s.startswith("//"):
        return True
    return False


def normalize_local_path(raw: str) -> Optional[Path]:
    """Parses a local folder/file path (Windows drive, file:// URI, ~, or POSIX absolute path).
    Returns None if the entry is an HTTP(S) URL or does not look like a local filesystem path.
    """
    s = _strip_wrapping_quotes(raw)
    if not s:
        return None
    low = s.lower()
    if low.startswith(("http://", "https://")):
        return None
    if is_unc_or_device_path(s):
        return None
    if low.startswith("file://"):
        parsed = urllib.parse.urlparse(s)
        path_str = urllib.parse.unquote(parsed.path or "")
        # On Windows, file:///D:/foo yields path "/D:/foo"
        if re.match(r"^/[A-Za-z]:[\\/]", path_str):
            path_str = path_str[1:]
        if not path_str:
            return None
        return Path(path_str)
    if _WIN_DRIVE_PATH_RE.match(s):
        return Path(s)
    if s.startswith(("~/", "~\\")):
        return Path(s).expanduser()
    if s.startswith("/") and not s.startswith("//"):
        return Path(s)
    return None


def looks_like_local_resource(raw: str) -> bool:
    return is_unc_or_device_path(raw) or (normalize_local_path(raw) is not None)


def parse_resource_entries(raw_text: str) -> list[str]:
    """Splits mixed cloud URLs and local folder/file paths without breaking spaces in local paths."""
    entries: list[str] = []
    for raw_line in str(raw_text or "").splitlines():
        line = raw_line.strip()
        if not line:
            continue
        if re.search(r"https?://", line, re.IGNORECASE):
            for part in re.split(r"[\s,;]+", line):
                cleaned = _strip_wrapping_quotes(part)
                if cleaned:
                    entries.append(cleaned)
        else:
            # Support semicolon/pipe-separated local paths on the same line, while keeping spaces intact
            if ";" in line or "|" in line:
                parts = [_strip_wrapping_quotes(p) for p in re.split(r"[;|]+", line) if _strip_wrapping_quotes(p)]
                if len(parts) > 1 and all(looks_like_local_resource(p) for p in parts):
                    entries.extend(parts)
                    continue
            cleaned = _strip_wrapping_quotes(line)
            if cleaned:
                entries.append(cleaned)
    return entries


def _natural_sort_key(path_obj: Path):
    return [int(tok) if tok.isdigit() else tok.lower() for tok in re.split(r"(\d+)", path_obj.name)]


def _sanitize_filename_segment(name: str, fallback: str = "file") -> str:
    invalid_chars = '<>:"/\\|?*\r\n\t'
    safe_name = "".join(c for c in str(name or "") if c not in invalid_chars).strip().strip(".")
    if not safe_name or safe_name in (".", ".."):
        return fallback
    return safe_name


def _unique_dest_path(output_dir: Path, filename: str) -> Path:
    invalid_chars = '<>:"/\\|?*'
    safe_name = "".join(c for c in str(filename or "") if c not in invalid_chars).strip()
    if not safe_name or safe_name in (".", ".."):
        safe_name = "image.png"
    candidate = output_dir / safe_name
    if not candidate.exists():
        return candidate
    stem = candidate.stem
    suffix = candidate.suffix
    idx = 2
    while True:
        alt = output_dir / f"{stem}_{idx}{suffix}"
        if not alt.exists():
            return alt
        idx += 1


# ── Google Drive Cookies & URL Helpers ────────────────────────────────────────


def get_default_gdrive_cookies_file() -> str:
    """Reads the saved `gdrive_cookies_file` path from FlowCue's user config directory without Qt dependency."""
    if os.environ.get("FLOWCUE_IGNORE_GLOBAL_GDRIVE_COOKIES") == "1":
        return ""
    try:
        base = os.environ.get("APPDATA") or os.path.expanduser("~")
        cfg_path = Path(base) / "Flow口播工具" / ".app_config.json"
        if cfg_path.is_file():
            with open(cfg_path, "r", encoding="utf-8") as fh:
                data = json.load(fh)
            if isinstance(data, dict):
                return str(data.get("gdrive_cookies_file") or "").strip()
    except Exception:
        pass
    return ""


def _is_google_cookie_domain(domain: str) -> bool:
    dom = str(domain or "").strip().lower().lstrip(".")
    return (
        dom == "google.com"
        or dom.endswith(".google.com")
        or dom == "googleusercontent.com"
        or dom.endswith(".googleusercontent.com")
    )


def _parse_netscape_google_cookies(cookies_file: str) -> dict:
    """Parses a Netscape-format cookies.txt file with full `#HttpOnly_` and session-cookie support.
    Strictly filters to Google/Googleusercontent domains and NEVER logs cookie values.
    """
    raw_path = str(cookies_file or "").strip()
    result = {
        "configured": bool(raw_path),
        "path": raw_path,
        "exists": False,
        "google_count": 0,
        "expired_google_count": 0,
        "has_auth_cookies": False,
        "has_drive_host_cookies": False,
        "cookies": [],
    }
    if not raw_path:
        return result

    p = Path(raw_path)
    if not p.is_file():
        return result
    result["exists"] = True

    now_ts = int(time.time())
    try:
        text = p.read_text(encoding="utf-8-sig", errors="replace")
    except Exception:
        return result

    for raw_line in text.splitlines():
        line = raw_line.strip()
        if not line:
            continue
        http_only = False
        if line.startswith("#HttpOnly_"):
            http_only = True
            line = line[len("#HttpOnly_"):]
        elif line.startswith("#"):
            continue

        parts = line.split("\t", 6)
        if len(parts) < 7:
            continue
        domain, _flag, path_val, secure_raw, expires_raw, name, value = parts
        domain = domain.strip()
        name = name.strip()
        if not domain or not name or not _is_google_cookie_domain(domain):
            continue

        try:
            exp_int = int(float(expires_raw.strip())) if expires_raw.strip() else 0
        except ValueError:
            exp_int = 0

        if exp_int > 0 and exp_int < now_ts:
            result["expired_google_count"] += 1
            continue

        expires = None if exp_int <= 0 else exp_int
        secure = secure_raw.strip().upper() == "TRUE"
        path_clean = path_val.strip() or "/"

        result["cookies"].append({
            "domain": domain,
            "path": path_clean,
            "secure": secure,
            "expires": expires,
            "name": name,
            "value": value,
            "http_only": http_only,
        })
        result["google_count"] += 1
        if name in _GOOGLE_AUTH_COOKIE_NAMES:
            result["has_auth_cookies"] = True
        if domain.lower().lstrip(".") == "drive.google.com":
            result["has_drive_host_cookies"] = True

    return result


def summarize_gdrive_cookies_file(cookies_file: str) -> dict:
    """Returns safe non-sensitive status metadata about a Google Drive cookies.txt file (no cookie values)."""
    parsed = _parse_netscape_google_cookies(cookies_file)
    parsed.pop("cookies", None)
    return parsed


def load_gdrive_cookies_into_session(session: requests.Session, cookies_file: str) -> dict:
    """Loads Google/Drive cookies (including `#HttpOnly_` and session cookies) into a requests.Session.
    Returns safe metadata without cookie values.
    """
    parsed = _parse_netscape_google_cookies(cookies_file)
    for ck in parsed["cookies"]:
        try:
            cookie_obj = requests.cookies.create_cookie(
                name=ck["name"],
                value=ck["value"],
                domain=ck["domain"],
                path=ck["path"],
                secure=ck["secure"],
                expires=ck["expires"],
                discard=(ck["expires"] is None),
                rest={"HttpOnly": None} if ck["http_only"] else {},
            )
            session.cookies.set_cookie(cookie_obj)
        except Exception:
            continue
    summary = dict(parsed)
    summary.pop("cookies", None)
    return summary


def create_sanitized_gdown_cookies_temp(cookies_file: str) -> Optional[Path]:
    """Creates a temporary MozillaCookieJar-compatible cookies.txt with `#HttpOnly_` stripped
    (because stdlib MozillaCookieJar silently skips `#HttpOnly_` lines). Caller MUST delete the returned file.
    """
    parsed = _parse_netscape_google_cookies(cookies_file)
    if not parsed["cookies"]:
        return None
    lines = ["# Netscape HTTP Cookie File"]
    for ck in parsed["cookies"]:
        dom = ck["domain"]
        flag = "TRUE" if dom.startswith(".") else "FALSE"
        sec = "TRUE" if ck["secure"] else "FALSE"
        exp = str(ck["expires"] if ck["expires"] is not None else 0)
        lines.append(f"{dom}\t{flag}\t{ck['path']}\t{sec}\t{exp}\t{ck['name']}\t{ck['value']}")
    fd, tmp_name = tempfile.mkstemp(prefix="fc_gd_ck_", suffix=".txt")
    try:
        try:
            os.chmod(tmp_name, 0o600)
        except OSError:
            pass
        with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as fh:
            fh.write("\n".join(lines) + "\n")
        return Path(tmp_name)
    except Exception:
        try:
            os.unlink(tmp_name)
        except OSError:
            pass
        return None


def extract_gdrive_folder_id(url: str) -> str:
    m = re.search(r"folders/([a-zA-Z0-9_-]+)", str(url or ""))
    return m.group(1) if m else ""


def extract_gdrive_file_id(url: str) -> str:
    text = str(url or "")
    for pat in (r"file/d/([a-zA-Z0-9_-]+)", r"[?&]id=([a-zA-Z0-9_-]+)"):
        m = re.search(pat, text)
        if m:
            return m.group(1)
    return ""


def extract_gdrive_resource_key(url: str) -> str:
    try:
        q = urllib.parse.parse_qs(urllib.parse.urlparse(str(url or "")).query)
        for key in ("resourcekey", "resourceKey"):
            vals = q.get(key)
            if vals and vals[0].strip():
                return vals[0].strip()
    except Exception:
        pass
    return ""


def extract_gdrive_authuser(url: str) -> Optional[str]:
    text = str(url or "")
    m = re.search(r"/u/(\d+)/", text)
    if m:
        return m.group(1)
    try:
        q = urllib.parse.parse_qs(urllib.parse.urlparse(text).query)
        vals = q.get("authuser")
        if vals and vals[0].strip().isdigit():
            return vals[0].strip()
    except Exception:
        pass
    return None


def _decode_js_single_quoted_string(raw: str) -> str:
    """Single-pass JS string unescaper for Google Drive's `window['_DRIVE_ivd'] = '...'` payload.
    Preserves UTF-8 non-ASCII characters (e.g. Chinese filenames) and properly translates `\\\\\\x22` -> `\\\"`.
    """
    simple_map = {
        "'": "'",
        '"': '"',
        "\\": "\\",
        "/": "/",
        "b": "\b",
        "f": "\f",
        "n": "\n",
        "r": "\r",
        "t": "\t",
    }

    def _repl(match: re.Match) -> str:
        tok = match.group(1)
        if tok.startswith("x") and len(tok) == 3:
            return chr(int(tok[1:], 16))
        if tok.startswith("u") and len(tok) == 5:
            return chr(int(tok[1:], 16))
        return simple_map.get(tok, tok)

    return _JS_ESCAPE_RE.sub(_repl, raw)


def _is_html_bytes(head: bytes) -> bool:
    sample = (head or b"").lstrip().lower()
    return sample.startswith((b"<!doctype html", b"<html", b"<head", b"<?xml"))


def _classify_gdrive_response_error(resp: requests.Response, html_head: str = "") -> str:
    """Classifies Google Drive error responses into: 'auth_required', 'quota', 'not_found', or ''."""
    status = int(getattr(resp, "status_code", 0) or 0)
    final_url = str(getattr(resp, "url", "") or "").lower()
    location = str((resp.headers.get("Location") if getattr(resp, "headers", None) else "") or "").lower()
    low = str(html_head or "").lower()

    if status in (401, 403):
        return "auth_required"
    if "accounts.google.com" in final_url or "servicelogin" in final_url:
        return "auth_required"
    if "accounts.google.com" in location or "servicelogin" in location:
        return "auth_required"
    if any(
        k in low
        for k in (
            "sign in to continue",
            "you need access",
            "request access",
            "需要访问权限",
            "需要存取權",
            "sign in - google accounts",
            "登录 - google",
            "登入 - google",
        )
    ):
        return "auth_required"
    if any(
        k in low
        for k in (
            "too many users have viewed or downloaded",
            "quota exceeded",
            "超出配额",
            "超過配額",
        )
    ):
        return "quota"
    if status == 404 or "sorry, the file you have requested does not exist" in low:
        return "not_found"
    return ""


def _parse_embedded_folder_view_html(html_text: str) -> tuple[bool, list[dict]]:
    """Parses `https://drive.google.com/embeddedfolderview?id=...` HTML.
    Returns `(page_valid, entries)` where each entry has `id, name, is_folder, resource_key`.
    """
    if not html_text:
        return False, []
    from bs4 import BeautifulSoup

    soup = BeautifulSoup(html_text, "html.parser")
    if soup.title is None or not (soup.title.string or "").strip():
        return False, []

    entries: list[dict] = []
    seen: set[tuple[bool, str]] = set()
    for a_tag in soup.find_all("a", href=True):
        href = str(a_tag.get("href") or "").strip()
        if not href:
            continue
        # Skip Google native Docs/Sheets/Slides (not downloadable raw binaries)
        if re.match(r"https?://docs\.google\.com/\w+/d/", href, re.IGNORECASE):
            continue

        title_el = a_tag.find(class_=re.compile("flip-entry-title"))
        raw_name = (title_el.get_text(" ", strip=True) if title_el else a_tag.get_text(" ", strip=True)).strip()
        rk = extract_gdrive_resource_key(href)

        folder_id = extract_gdrive_folder_id(href)
        if folder_id:
            key = (True, folder_id)
            if key not in seen:
                seen.add(key)
                entries.append({
                    "id": folder_id,
                    "name": _sanitize_filename_segment(raw_name, f"folder_{folder_id[:8]}"),
                    "is_folder": True,
                    "resource_key": rk,
                })
            continue

        file_id = extract_gdrive_file_id(href)
        if file_id and ("drive.google.com" in href.lower() or "/file/d/" in href.lower()):
            key = (False, file_id)
            if key not in seen:
                seen.add(key)
                entries.append({
                    "id": file_id,
                    "name": _sanitize_filename_segment(raw_name, f"file_{file_id[:8]}"),
                    "is_folder": False,
                    "resource_key": rk,
                })

    return True, entries


def _parse_gdrive_ivd_html(html_text: str) -> tuple[bool, list[dict]]:
    """Parses Google Drive folder SSR page `window['_DRIVE_ivd'] = '...'` JSON array.
    Essential fallback when Google Workspace disables `embeddedfolderview` or requires full Drive session auth.
    """
    if not html_text or "_DRIVE_ivd" not in html_text:
        return False, []

    m = re.search(r"window\['_DRIVE_ivd'\]\s*=\s*'((?:\\.|[^'\\])*)'", html_text)
    if not m:
        return False, []
    try:
        decoded = _decode_js_single_quoted_string(m.group(1))
        data = json.loads(decoded)
    except Exception:
        return False, []

    if not isinstance(data, list):
        return False, []
    raw_items = data[0] if (len(data) > 0 and isinstance(data[0], list)) else []
    entries: list[dict] = []
    seen: set[tuple[bool, str]] = set()
    for it in raw_items:
        if not isinstance(it, list) or len(it) < 4:
            continue
        item_id = str(it[0] or "").strip()
        item_name = str(it[2] or "").strip()
        mime_type = str(it[3] or "").strip().lower()
        if not item_id:
            continue
        is_folder = mime_type == "application/vnd.google-apps.folder"
        if not is_folder and mime_type.startswith("application/vnd.google-apps."):
            # Skip Google Docs / Sheets / Slides / Shortcuts
            continue
        key = (is_folder, item_id)
        if key in seen:
            continue
        seen.add(key)
        entries.append({
            "id": item_id,
            "name": _sanitize_filename_segment(item_name, f"{'folder' if is_folder else 'file'}_{item_id[:8]}"),
            "is_folder": is_folder,
            "resource_key": "",
        })
    return True, entries


def _list_single_gdrive_folder(
    session: requests.Session,
    folder_id: str,
    *,
    resource_key: str = "",
    authuser: Optional[str] = None,
    has_cookies: bool = False,
) -> tuple[list[dict], Optional[str]]:
    """Lists direct children of one Google Drive folder using dual endpoints:
    1) `embeddedfolderview` (no 50-file cap),
    2) `/drive/folders/<id>` (`_DRIVE_ivd` JSON fallback, works on Workspace-restricted folders).
    When cookies are loaded and no explicit authuser is specified, automatically retries `authuser=0,1,2` on 401/403.
    """
    if authuser is not None:
        au_candidates: list[Optional[str]] = [str(authuser)]
    elif has_cookies:
        au_candidates = [None, "1", "2"]
    else:
        au_candidates = [None]

    saw_auth_denied = False
    saw_not_found = False

    for au in au_candidates:
        # Engine 1: embeddedfolderview (supports >50 files cleanly)
        embed_params = {"id": folder_id}
        if resource_key:
            embed_params["resourcekey"] = resource_key
        if au is not None:
            embed_params["authuser"] = au
        try:
            resp = session.get(
                "https://drive.google.com/embeddedfolderview",
                params=embed_params,
                timeout=(15, 30),
                allow_redirects=True,
            )
            html_head = resp.text[:8192] if resp.text else ""
            err_kind = _classify_gdrive_response_error(resp, html_head)
            if err_kind == "auth_required":
                saw_auth_denied = True
            elif err_kind == "not_found":
                saw_not_found = True
            elif resp.status_code == 200:
                valid, entries = _parse_embedded_folder_view_html(resp.text)
                if valid and (entries or not has_cookies):
                    return entries, au
        except Exception:
            pass

        # Engine 2: Full /drive/folders/<id> page (`_DRIVE_ivd` JSON — crucial for Workspace/private folders)
        if au is not None:
            folder_url = f"https://drive.google.com/drive/u/{au}/folders/{folder_id}"
        else:
            folder_url = f"https://drive.google.com/drive/folders/{folder_id}"
        f_params = {}
        if resource_key:
            f_params["resourcekey"] = resource_key
        try:
            resp2 = session.get(
                folder_url,
                params=f_params or None,
                timeout=(15, 30),
                allow_redirects=True,
            )
            html_head2 = resp2.text[:16384] if resp2.text else ""
            err_kind2 = _classify_gdrive_response_error(resp2, html_head2)
            if err_kind2 == "auth_required":
                saw_auth_denied = True
                continue
            if err_kind2 == "not_found":
                saw_not_found = True
                continue
            if resp2.status_code == 200:
                valid2, entries2 = _parse_gdrive_ivd_html(resp2.text)
                if valid2:
                    return entries2, au
        except Exception:
            pass

    if saw_auth_denied:
        raise GDriveAuthRequiredError(f"Google Drive folder {folder_id} requires authentication (401/403/ServiceLogin).")
    if saw_not_found:
        raise FileNotFoundError(f"Google Drive 文件夹不存在或已被删除 (ID: {folder_id})。")
    return [], authuser


def list_gdrive_folder_files(
    session: requests.Session,
    folder_id: str,
    *,
    resource_key: str = "",
    authuser: Optional[str] = None,
    has_cookies: bool = False,
    recursive: bool = True,
    max_depth: int = 8,
    cancel_check: Optional[Callable[[], bool]] = None,
) -> tuple[list[dict], Optional[str]]:
    """Lists files inside a Google Drive folder (optionally recursing subfolders with cycle & depth guards).
    Returns `(files, effective_authuser)` where each file dict has `id, name, rel_path, resource_key`.
    """
    collected: list[dict] = []
    visited_folders: set[str] = set()
    effective_au = authuser

    def _walk(cur_fid: str, cur_rk: str, prefix: Path, depth: int):
        nonlocal effective_au
        if cur_fid in visited_folders or depth > max_depth:
            return
        if cancel_check and cancel_check():
            return
        visited_folders.add(cur_fid)
        entries, resolved_au = _list_single_gdrive_folder(
            session,
            cur_fid,
            resource_key=cur_rk,
            authuser=effective_au,
            has_cookies=has_cookies,
        )
        if effective_au is None and resolved_au is not None:
            effective_au = resolved_au
        for ent in entries:
            if cancel_check and cancel_check():
                return
            if ent["is_folder"]:
                if recursive:
                    sub_dir = prefix / _sanitize_filename_segment(ent["name"], f"folder_{ent['id'][:8]}")
                    _walk(ent["id"], ent.get("resource_key", ""), sub_dir, depth + 1)
            else:
                safe_name = _sanitize_filename_segment(ent["name"], f"file_{ent['id'][:8]}")
                rel_path = (prefix / safe_name) if str(prefix) != "." else Path(safe_name)
                collected.append({
                    "id": ent["id"],
                    "name": safe_name,
                    "rel_path": rel_path.as_posix(),
                    "resource_key": ent.get("resource_key", ""),
                })

    _walk(folder_id, resource_key, Path("."), 0)
    return collected, effective_au


def _extract_filename_from_cd(cd: str, fallback: str) -> str:
    filename = fallback
    if cd:
        fname_star_match = re.findall(r"filename\*=UTF-8''([^;\s]+)", cd, re.IGNORECASE)
        if fname_star_match:
            filename = urllib.parse.unquote(fname_star_match[0])
        else:
            fname_match = re.findall(r'filename="([^"]+)"', cd, re.IGNORECASE)
            if fname_match:
                raw_name = fname_match[0]
                try:
                    filename = raw_name.encode("latin1").decode("utf-8")
                except Exception:
                    filename = raw_name
    invalid_chars = '<>:"/\\|?*'
    filename = "".join(c for c in filename if c not in invalid_chars).strip()
    if not filename or filename in (".", ".."):
        return fallback
    return filename


def download_gdrive_file_with_session(
    session: requests.Session,
    file_id: str,
    *,
    output_dir: Path,
    target_path: Optional[Path] = None,
    resource_key: str = "",
    authuser: Optional[str] = None,
    has_cookies: bool = False,
    cancel_check: Optional[Callable[[], bool]] = None,
) -> tuple[bool, str, str]:
    """Downloads a Google Drive file via an existing (anonymous or cookie-authenticated) requests.Session.
    Returns `(success, path_or_err, error_kind)` where `error_kind` is `"" | "auth_required" | "quota" | "not_found" | "cancelled" | "other"`.
    """
    from services.ref_video_downloader import _parse_gdrive_confirm_form

    base_params: dict[str, str] = {"id": file_id, "export": "download"}
    if resource_key:
        base_params["resourcekey"] = resource_key
    if authuser is not None:
        base_params["authuser"] = str(authuser)

    if has_cookies:
        # Authenticated files: try drive.google.com/uc FIRST so drive.google.com host cookies (OSID) participate
        endpoints = [
            ("https://drive.google.com/uc", dict(base_params)),
            ("https://drive.usercontent.google.com/download", {**base_params, "confirm": "t"}),
        ]
    else:
        endpoints = [
            ("https://drive.usercontent.google.com/download", dict(base_params)),
            ("https://drive.google.com/uc", dict(base_params)),
        ]

    saw_auth_required = False
    saw_quota = False
    saw_not_found = False
    last_err = "未知错误"

    for ep_url, ep_params in endpoints:
        if cancel_check and cancel_check():
            return False, "下载已取消", "cancelled"
        response = None
        try:
            response = session.get(ep_url, params=ep_params, stream=True, timeout=(15, 90), allow_redirects=True)
            content_type = (response.headers.get("Content-Type") or "").lower()

            err_kind = _classify_gdrive_response_error(response)
            if err_kind == "auth_required":
                saw_auth_required = True
                last_err = f"HTTP {response.status_code}（需要 Google 登录权限）"
                response.close()
                continue
            if err_kind == "not_found":
                saw_not_found = True
                last_err = "Google Drive 文件不存在或已被删除"
                response.close()
                continue

            # Handle virus-scan confirmation `<form id="download-form">` HTML page
            if response.status_code == 200 and "text/html" in content_type:
                html_content = response.text[:65536]
                resp_url = response.url or ep_url
                response.close()

                html_err_kind = _classify_gdrive_response_error(response, html_content)
                if html_err_kind == "auth_required":
                    saw_auth_required = True
                    last_err = "Google Drive 要求登录或无权访问"
                    continue
                if html_err_kind == "quota":
                    saw_quota = True
                    last_err = "Google Drive 文件已触发当日下载配额限制"
                    continue
                if html_err_kind == "not_found":
                    saw_not_found = True
                    last_err = "Google Drive 文件不存在或已被删除"
                    continue

                parsed_form = _parse_gdrive_confirm_form(html_content, resp_url)
                if parsed_form:
                    form_action, form_params = parsed_form
                    form_params.setdefault("id", file_id)
                    form_params.setdefault("export", "download")
                    form_params.setdefault("confirm", "t")
                    if resource_key:
                        form_params.setdefault("resourcekey", resource_key)
                    if authuser is not None:
                        form_params.setdefault("authuser", str(authuser))
                    response = session.get(form_action, params=form_params, stream=True, timeout=(15, 90), allow_redirects=True)
                else:
                    confirm_params = {**ep_params, "confirm": "t"}
                    response = session.get(ep_url, params=confirm_params, stream=True, timeout=(15, 90), allow_redirects=True)
                content_type = (response.headers.get("Content-Type") or "").lower()

                err_kind2 = _classify_gdrive_response_error(response)
                if err_kind2 == "auth_required":
                    saw_auth_required = True
                    last_err = f"HTTP {response.status_code}（需要 Google 登录权限）"
                    response.close()
                    continue

            if response.status_code != 200:
                last_err = f"HTTP 状态码 {response.status_code}"
                response.close()
                continue

            if "text/html" in content_type:
                html_tail = response.text[:16384]
                html_err_kind2 = _classify_gdrive_response_error(response, html_tail)
                response.close()
                if html_err_kind2 == "auth_required":
                    saw_auth_required = True
                    last_err = "Google Drive 要求登录或无权访问"
                elif html_err_kind2 == "quota":
                    saw_quota = True
                    last_err = "Google Drive 文件已触发当日下载配额限制"
                else:
                    last_err = "Google Drive 返回确认/权限网页而非文件内容"
                continue

            if target_path is not None:
                dest_path = Path(target_path)
                dest_path.parent.mkdir(parents=True, exist_ok=True)
            else:
                filename = _extract_filename_from_cd(response.headers.get("Content-Disposition") or "", f"file_{file_id}")
                dest_path = (output_dir / filename).resolve()
                if not dest_path.is_relative_to(output_dir.resolve()):
                    dest_path = output_dir / f"file_{file_id}"
                dest_path.parent.mkdir(parents=True, exist_ok=True)

            tmp_part = dest_path.parent / f".{dest_path.name}.part"
            first_chunk = b""
            written = 0
            try:
                with open(tmp_part, "wb") as fh:
                    for chunk in response.iter_content(32768):
                        if cancel_check and cancel_check():
                            response.close()
                            tmp_part.unlink(missing_ok=True)
                            return False, "下载已取消", "cancelled"
                        if chunk:
                            if not first_chunk:
                                first_chunk = chunk[:512]
                                if _is_html_bytes(first_chunk):
                                    break
                            fh.write(chunk)
                            written += len(chunk)
            finally:
                response.close()

            if _is_html_bytes(first_chunk) or written == 0:
                tmp_part.unlink(missing_ok=True)
                html_preview = first_chunk.decode("utf-8", errors="ignore")
                if _classify_gdrive_response_error(response, html_preview) == "auth_required":
                    saw_auth_required = True
                    last_err = "Google Drive 返回登录网页而非文件内容"
                else:
                    last_err = "Google Drive 返回空内容或网页而非文件"
                continue

            os.replace(tmp_part, dest_path)
            return True, str(dest_path), ""
        except Exception as exc:
            last_err = str(exc)
            if response is not None:
                try:
                    response.close()
                except Exception:
                    pass

    if saw_auth_required:
        return False, last_err, "auth_required"
    if saw_quota:
        return False, last_err, "quota"
    if saw_not_found:
        return False, last_err, "not_found"
    return False, last_err, "other"


def _safe_gdown_download_folder(**kwargs):
    """Version-safe wrapper around gdown.download_folder that filters unsupported kwargs and guards stderr=None."""
    sig = inspect.signature(gdown.download_folder)
    params = sig.parameters
    has_var_kw = any(p.kind == inspect.Parameter.VAR_KEYWORD for p in params.values())
    filtered = kwargs if has_var_kw else {k: v for k, v in kwargs.items() if k in params}

    orig_stderr = sys.stderr
    orig_stdout = sys.stdout
    try:
        if sys.stderr is None:
            sys.stderr = io.StringIO()
        if sys.stdout is None:
            sys.stdout = io.StringIO()
        return gdown.download_folder(**filtered)
    finally:
        sys.stderr = orig_stderr
        sys.stdout = orig_stdout


def format_gdrive_auth_error(idx: int, cookie_summary: dict, detail: str = "") -> str:
    """Builds a crystal-clear, actionable Chinese error message for Google Drive 401/403/ServiceLogin failures."""
    prefix = f"链接 #{idx + 1}"
    if not cookie_summary.get("configured"):
        return (
            f"{prefix} 需要 Google 账号登录权限（HTTP 401 / 链接未设为「知道链接的任何人均可查看」）。\n"
            f"  解决方法（二选一）：\n"
            f"  ① 点击「🍪 网盘Cookie」导入从已登录该网盘的浏览器导出的 Google Drive cookies.txt（只需配置一次，全局永久生效）；\n"
            f"  ② 或联系发链接的同事，将云盘文件夹/文件权限改为「知道链接的任何人均可查看」。"
        )
    if not cookie_summary.get("exists"):
        return (
            f"{prefix} 需要 Google 登录权限，但当前配置的网盘 Cookie 文件不存在：\n"
            f"  {cookie_summary.get('path')}\n"
            f"  请点击「🍪 网盘Cookie」重新选择有效的 cookies.txt。"
        )
    if not cookie_summary.get("has_auth_cookies"):
        expired_cnt = int(cookie_summary.get("expired_google_count") or 0)
        if expired_cnt > 0:
            return (
                f"{prefix} 需要 Google 登录权限，但当前网盘 Cookie 文件中的 Google 登录凭证已全部过期（共 {expired_cnt} 条过期）。\n"
                f"  请在能正常打开该链接的浏览器中访问 drive.google.com，重新导出 cookies.txt 后导入。"
            )
        return (
            f"{prefix} 需要 Google 登录权限，但当前网盘 Cookie 文件中未包含 Google 登录 Cookie（可能选成了其他网站的 cookies.txt）。\n"
            f"  请在能正常打开该链接的浏览器中打开 drive.google.com，用 Cookie 导出插件导出 Netscape 格式 cookies.txt 后重新导入。"
        )
    return (
        f"{prefix} 仍被 Google Drive 拒绝访问（HTTP 401/无权限）。\n"
        f"  当前网盘 Cookie 可能已失效，或导出该 Cookie 的 Google 账号无权查看此链接。\n"
        f"  请用能打开该链接的浏览器访问 drive.google.com，重新导出最新 cookies.txt 并点击「🍪 网盘Cookie」替换。"
    )


class DownloadThread(QThread):
    """Asynchronous background thread supporting Google Drive (public & cookie-authenticated) and local folder/image paths."""

    status_signal = pyqtSignal(str)  # Emits progress messages
    finished_signal = pyqtSignal(bool, str)  # Emits (success, message)

    def __init__(self, url, output_dir, parent=None, cookies_file: Optional[str] = None):
        super().__init__(parent)
        self.urls = parse_resource_entries(url)
        self.output_dir = Path(output_dir)
        if cookies_file is None:
            self.cookies_file = get_default_gdrive_cookies_file()
        else:
            self.cookies_file = str(cookies_file or "").strip()

    def stop(self):
        """Stops the download thread safely."""
        try:
            self.requestInterruption()
            if self.isRunning():
                self.quit()
                self.wait(2000)
        except RuntimeError:
            pass

    def _copy_local_resource(self, raw_entry: str, idx: int) -> tuple[bool, int, str]:
        """Copies image(s) from a local folder or image file into self.output_dir."""
        if is_unc_or_device_path(raw_entry):
            return False, 0, f"来源 #{idx+1} 拒绝访问: 安全拦截，禁止读取网络共享 (UNC) 或设备路径。"

        src_path = normalize_local_path(raw_entry)
        if src_path is None:
            return False, 0, f"来源 #{idx+1} 格式无效（请提供谷歌云盘链接或本地文件夹/图片路径）。"

        if not src_path.exists():
            return False, 0, f"来源 #{idx+1} 本地路径不存在: {src_path}"

        if src_path.is_symlink():
            return False, 0, f"来源 #{idx+1} 安全拦截: 不支持符号链接路径: {src_path}"

        out_resolved = self.output_dir.resolve()
        src_resolved = src_path.resolve()

        if src_path.is_file():
            if src_path.suffix.lower() not in SUPPORTED_LOCAL_IMAGE_EXTENSIONS:
                return False, 0, (
                    f"来源 #{idx+1} 不是支持的图片格式 "
                    f"({', '.join(SUPPORTED_LOCAL_IMAGE_EXTENSIONS)}): {src_path.name}"
                )
            if src_resolved.parent == out_resolved:
                self.status_signal.emit(f"本地图片已在目标目录中: {src_path.name}")
                return True, 0, ""
            dest_file = _unique_dest_path(self.output_dir, src_path.name)
            shutil.copyfile(src_path, dest_file)
            self.status_signal.emit(f"已复制本地图片: {src_path.name}")
            return True, 1, ""

        if src_path.is_dir():
            if src_resolved == out_resolved:
                self.status_signal.emit("本地文件夹即为当前任务资源目录，跳过重复复制。")
                return True, 0, ""

            # 优先读取文件夹顶层图片；若顶层无图片则安全递归子目录（跳过符号链接、隐藏目录与目标自身目录）
            img_files: list[Path] = []
            for item in src_path.iterdir():
                if item.is_symlink() or not item.is_file():
                    continue
                if item.suffix.lower() in SUPPORTED_LOCAL_IMAGE_EXTENSIONS:
                    img_files.append(item)

            if not img_files:
                for dirpath, dirnames, filenames in os.walk(src_path, followlinks=False):
                    cur_dir = Path(dirpath)
                    kept_dirs = []
                    for d in dirnames:
                        if d.startswith("."):
                            continue
                        sub = cur_dir / d
                        if sub.is_symlink():
                            continue
                        try:
                            if sub.resolve() == out_resolved:
                                continue
                        except OSError:
                            continue
                        kept_dirs.append(d)
                    dirnames[:] = kept_dirs
                    for fn in filenames:
                        f = cur_dir / fn
                        if f.is_symlink() or not f.is_file():
                            continue
                        if f.suffix.lower() in SUPPORTED_LOCAL_IMAGE_EXTENSIONS:
                            img_files.append(f)

            img_files.sort(key=_natural_sort_key)
            if not img_files:
                return False, 0, (
                    f"来源 #{idx+1} 本地文件夹内未找到图片文件 "
                    f"({', '.join(SUPPORTED_LOCAL_IMAGE_EXTENSIONS)}): {src_path}"
                )

            copied = 0
            total_imgs = len(img_files)
            base_ts = time.time()
            for f_idx, img in enumerate(img_files):
                if self.isInterruptionRequested():
                    self.status_signal.emit("⛔ 本地导入已取消")
                    break
                try:
                    if img.resolve().parent == out_resolved:
                        continue
                except OSError:
                    pass
                dest_file = _unique_dest_path(self.output_dir, img.name)
                shutil.copyfile(img, dest_file)
                try:
                    ts = base_ts + f_idx * 0.001
                    os.utime(dest_file, (ts, ts))
                except OSError:
                    pass
                copied += 1
                self.status_signal.emit(f"正在复制本地图片 ({f_idx + 1}/{total_imgs}): {img.name}")

            return True, copied, ""

        return False, 0, f"来源 #{idx+1} 不是有效的本地文件或文件夹: {src_path}"

    def _build_gdrive_session(self) -> tuple[requests.Session, dict]:
        session = requests.Session()
        session.headers.update({"User-Agent": _BROWSER_USER_AGENT})
        cookie_summary = load_gdrive_cookies_into_session(session, self.cookies_file)
        return session, cookie_summary

    def run(self):
        if not self.urls:
            self.finished_signal.emit(False, "未找到任何云端链接或本地路径。")
            return

        sanitized_cookie_tmp: Optional[Path] = None
        gdrive_session: Optional[requests.Session] = None
        try:
            self.status_signal.emit("正在初始化素材目录...")
            self.output_dir.mkdir(parents=True, exist_ok=True)

            gdrive_session, cookie_summary = self._build_gdrive_session()
            has_google_cookies = bool(cookie_summary.get("google_count", 0) > 0)
            if has_google_cookies:
                sanitized_cookie_tmp = create_sanitized_gdown_cookies_temp(self.cookies_file)

            success_count = 0
            cloud_ok = 0
            local_ok = 0
            copied_local_images = 0
            fail_details = []
            total = len(self.urls)

            for idx, url in enumerate(self.urls):
                if self.isInterruptionRequested():
                    self.status_signal.emit("⛔ 下载/导入已取消")
                    break

                short_url = url[:45] + "..." if len(url) > 45 else url

                # 0. Local path branch (local folder or local image file)
                if looks_like_local_resource(url):
                    self.status_signal.emit(f"正在从本地路径导入第 {idx+1}/{total} 个来源: {short_url}")
                    try:
                        ok_local, copied_cnt, err_msg = self._copy_local_resource(url, idx)
                        if ok_local:
                            success_count += 1
                            local_ok += 1
                            copied_local_images += copied_cnt
                        else:
                            fail_details.append(err_msg)
                    except Exception as le:
                        fail_details.append(f"来源 #{idx+1} 本地复制报错: {str(le)}")
                    continue

                self.status_signal.emit(f"正在处理第 {idx+1}/{total} 个云端链接: {short_url}")

                # 1. Format Validation for cloud links
                if not (url.startswith("http://") or url.startswith("https://")):
                    fail_details.append(
                        f"来源 #{idx+1} 拒绝处理: 格式无效（需为 http/https 谷歌云盘链接，或有效的本地文件夹/图片绝对路径）。"
                    )
                    continue

                # 2. Security Check: Restrict strictly to Google Drive domains
                try:
                    parsed_url = urllib.parse.urlparse(url)
                    hostname = (parsed_url.hostname or "").lower()
                    allowed_hosts = {"drive.google.com", "docs.google.com"}
                    is_valid_drive_host = (
                        hostname in allowed_hosts
                        or hostname.endswith(".drive.google.com")
                        or hostname.endswith(".docs.google.com")
                    )
                except Exception:
                    is_valid_drive_host = False

                if not is_valid_drive_host:
                    fail_details.append(f"链接 #{idx+1} 拒绝下载: 安全拦截，只允许下载 Google Drive / Docs 官方链接。")
                    continue

                # 3. Parse Google Drive ID, resourcekey, authuser and distinguish file/folder
                is_folder = "folders/" in url
                file_id = extract_gdrive_folder_id(url) if is_folder else extract_gdrive_file_id(url)
                resource_key = extract_gdrive_resource_key(url)
                authuser = extract_gdrive_authuser(url)

                try:
                    if is_folder:
                        folder_success = False
                        folder_auth_failed = False

                        # Primary: authenticated/public dual-engine folder listing (embeddedfolderview + _DRIVE_ivd)
                        if file_id:
                            try:
                                mode_hint = "（已携带网盘 Cookie）" if has_google_cookies else ""
                                self.status_signal.emit(f"正在获取文件夹内容列表{mode_hint}...")
                                listed_files, resolved_au = list_gdrive_folder_files(
                                    gdrive_session,
                                    file_id,
                                    resource_key=resource_key,
                                    authuser=authuser,
                                    has_cookies=has_google_cookies,
                                    recursive=True,
                                    cancel_check=self.isInterruptionRequested,
                                )
                                if listed_files:
                                    folder_file_count = len(listed_files)
                                    folder_success_count = 0
                                    folder_item_auth_fail = 0
                                    for f_idx, item in enumerate(listed_files):
                                        if self.isInterruptionRequested():
                                            self.status_signal.emit("⛔ 下载已取消")
                                            break
                                        self.status_signal.emit(
                                            f"正在下载文件夹内容 ({f_idx + 1}/{folder_file_count}): {item['name']}"
                                        )
                                        target_file = (self.output_dir / item["rel_path"]).resolve()
                                        if not target_file.is_relative_to(self.output_dir.resolve()):
                                            fail_details.append(
                                                f"链接 #{idx+1} 检测到非法路径穿越文件名，已跳过: {item['rel_path']}"
                                            )
                                            continue
                                        ok_item, _path_or_err, err_kind = download_gdrive_file_with_session(
                                            gdrive_session,
                                            item["id"],
                                            output_dir=self.output_dir,
                                            target_path=target_file,
                                            resource_key=item.get("resource_key") or resource_key,
                                            authuser=resolved_au,
                                            has_cookies=has_google_cookies,
                                            cancel_check=self.isInterruptionRequested,
                                        )
                                        if not ok_item and err_kind not in ("cancelled",):
                                            from services.ref_video_downloader import _safe_gdown_download
                                            res = _safe_gdown_download(
                                                id=item["id"],
                                                output=str(target_file),
                                                quiet=True,
                                                fuzzy=True,
                                                use_cookies=bool(sanitized_cookie_tmp),
                                                cookies_file=str(sanitized_cookie_tmp) if sanitized_cookie_tmp else None,
                                            )
                                            ok_item = bool(res) and target_file.is_file() and target_file.stat().st_size > 0
                                        if ok_item:
                                            folder_success_count += 1
                                        elif err_kind == "auth_required":
                                            folder_item_auth_fail += 1

                                    if folder_success_count == folder_file_count:
                                        success_count += 1
                                        cloud_ok += 1
                                        folder_success = True
                                    elif folder_success_count > 0:
                                        success_count += 1
                                        cloud_ok += 1
                                        folder_success = True
                                        fail_details.append(
                                            f"链接 #{idx+1} (文件夹): 部分文件下载失败 ({folder_success_count}/{folder_file_count})。"
                                        )
                                    elif folder_item_auth_fail > 0:
                                        folder_auth_failed = True
                            except GDriveAuthRequiredError:
                                folder_auth_failed = True
                            except FileNotFoundError as fnf:
                                fail_details.append(f"链接 #{idx+1} 报错: {fnf}")
                                folder_success = True  # Already reported clearly; do not retry gdown
                            except Exception as fe:
                                self.status_signal.emit(f"直连解析文件夹失败: {str(fe)}，尝试备用 gdown 模式...")

                        if not folder_success and folder_auth_failed:
                            fail_details.append(format_gdrive_auth_error(idx, cookie_summary))
                        elif not folder_success:
                            # Fallback to standard gdown folder downloader (using sanitized cookie file if available)
                            try:
                                res = _safe_gdown_download_folder(
                                    url=url,
                                    output=str(self.output_dir),
                                    quiet=True,
                                    use_cookies=bool(sanitized_cookie_tmp),
                                    cookies_file=str(sanitized_cookie_tmp) if sanitized_cookie_tmp else None,
                                )
                                if res is not None and len(res) > 0:
                                    success_count += 1
                                    cloud_ok += 1
                                elif res is not None:
                                    fail_details.append(f"链接 #{idx+1} (文件夹) 内为空，未找到可下载的文件。")
                                else:
                                    fail_details.append(format_gdrive_auth_error(idx, cookie_summary))
                            except Exception as gfe:
                                gfe_msg = str(gfe)
                                if any(k in gfe_msg.lower() for k in ("401", "403", "anyone with the link", "permission", "servicelogin")):
                                    fail_details.append(format_gdrive_auth_error(idx, cookie_summary, gfe_msg))
                                else:
                                    fail_details.append(f"链接 #{idx+1} 报错: {gfe_msg}")
                    else:
                        # Single file download: try authenticated/public direct download first
                        fail_reason = ""
                        err_kind = ""
                        if file_id:
                            ok_file, path_or_err, err_kind = download_gdrive_file_with_session(
                                gdrive_session,
                                file_id,
                                output_dir=self.output_dir,
                                resource_key=resource_key,
                                authuser=authuser,
                                has_cookies=has_google_cookies,
                                cancel_check=self.isInterruptionRequested,
                            )
                            if ok_file:
                                success_count += 1
                                cloud_ok += 1
                                continue
                            fail_reason = path_or_err
                        else:
                            fail_reason = "未能解析出文件 ID"

                        if err_kind == "auth_required":
                            fail_details.append(format_gdrive_auth_error(idx, cookie_summary, fail_reason))
                            continue
                        if err_kind == "cancelled":
                            continue

                        # Fallback to gdown for non-auth edge cases
                        self.status_signal.emit(f"直接下载链接 #{idx+1} 失败 ({fail_reason})，尝试备用 gdown 模式...")
                        from services.ref_video_downloader import _safe_gdown_download
                        res = _safe_gdown_download(
                            url=url if not file_id else None,
                            id=file_id or None,
                            output=str(self.output_dir) + "/",
                            quiet=True,
                            fuzzy=True,
                            use_cookies=bool(sanitized_cookie_tmp),
                            cookies_file=str(sanitized_cookie_tmp) if sanitized_cookie_tmp else None,
                        )
                        if res:
                            success_count += 1
                            cloud_ok += 1
                        else:
                            fail_details.append(f"链接 #{idx+1} (文件) 下载失败: {fail_reason}")
                except Exception as e:
                    e_str = str(e)
                    if any(k in e_str.lower() for k in ("401", "403", "anyone with the link", "servicelogin")):
                        fail_details.append(format_gdrive_auth_error(idx, cookie_summary, e_str))
                    else:
                        fail_details.append(f"链接 #{idx+1} 报错: {e_str}")

            if success_count == total:
                if local_ok > 0 and cloud_ok == 0:
                    self.finished_signal.emit(
                        True, f"成功从本地导入全部 {total} 个来源（共复制 {copied_local_images} 张图片）！"
                    )
                elif local_ok > 0 and cloud_ok > 0:
                    self.finished_signal.emit(
                        True,
                        f"成功获取全部 {total} 个资源（云端 {cloud_ok} 个，本地 {local_ok} 个 / 共复制 {copied_local_images} 张图片）！",
                    )
                else:
                    self.finished_signal.emit(True, f"成功下载了全部 {total} 个资源！")
            else:
                msg = f"资源获取未全部完成 ({success_count}/{total} 成功)。\n失败详情:\n" + "\n".join(fail_details)
                self.finished_signal.emit(success_count > 0, msg)

        except Exception as e:
            err_msg = str(e)
            print(f"Download thread error: {err_msg}")
            self.finished_signal.emit(False, f"下载线程异常: {err_msg}")
        finally:
            if gdrive_session is not None:
                try:
                    gdrive_session.close()
                except Exception:
                    pass
            if sanitized_cookie_tmp is not None:
                try:
                    sanitized_cookie_tmp.unlink(missing_ok=True)
                except OSError:
                    pass

    def _download_file_direct(self, file_id, target_path=None):
        """Backward-compatible helper that downloads a Google Drive file using current cookie configuration."""
        session, cookie_summary = self._build_gdrive_session()
        try:
            ok, path_or_err, _kind = download_gdrive_file_with_session(
                session,
                file_id,
                output_dir=self.output_dir,
                target_path=Path(target_path) if target_path else None,
                has_cookies=bool(cookie_summary.get("google_count", 0) > 0),
                cancel_check=self.isInterruptionRequested,
            )
            return ok, path_or_err
        finally:
            try:
                session.close()
            except Exception:
                pass
