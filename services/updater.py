# -*- coding: utf-8 -*-
"""
在线检查更新 / 一键下载安装。

- 通过 GitHub Releases 公共 API 获取最新版本（无需 token）
- 下载 FlowCue-Setup-x.y.z.exe 到临时目录，校验大小与来源域名
- 以 /SILENT 方式启动安装包：安装程序会自动关闭本程序、覆盖安装并重新启动；
  用户设置保存在 %APPDATA%，不受影响。
"""
import os
import re
import sys
import html
import time
import hashlib
import tempfile
import subprocess
from urllib.parse import urljoin, urlparse

import requests
from PyQt6.QtCore import QThread, pyqtSignal

from version import __version__, GITHUB_REPO

API_URL = f"https://api.github.com/repos/{GITHUB_REPO}/releases/latest"
RELEASES_LIST_API_URL = f"https://api.github.com/repos/{GITHUB_REPO}/releases?per_page=10"
RELEASES_BASE_URL = f"https://github.com/{GITHUB_REPO}/releases"
RELEASES_PAGE_URL = f"https://github.com/{GITHUB_REPO}/releases/latest"
FALLBACK_EXT_URL = f"https://github.com/{GITHUB_REPO}/releases/latest/download/FlowCue-Extension.7z"
ALLOWED_DOWNLOAD_HOSTS = ("github.com", "objects.githubusercontent.com",
                          "release-assets.githubusercontent.com", "api.github.com")
# 备用下载线路（国内 / VPN 环境下 GitHub 官方地址经常 504 / 超时）。
# 安全：镜像线路只在「发布页提供了 SHA-256」时才启用，下载完成后必须校验通过才会使用/安装，
# 因此即使镜像被篡改也无法让用户运行被替换的安装包。
MIRROR_PREFIXES = ("https://ghfast.top/", "https://gh-proxy.com/")
RETRIES_PER_ROUTE = 3
SETUP_RE = re.compile(r"^FlowCue-Setup-.*\.exe$", re.IGNORECASE)
EXT_RE = re.compile(r"^FlowCue-Extension.*\.(7z|zip)$", re.IGNORECASE)
# 若未来为安装包购置受信任代码签名证书，可填入 40 位十六进制 SHA-1 证书指纹（或通过环境变量 FLOWCUE_SIGNER_THUMBPRINT 启用强制校验）
EXPECTED_SIGNER_THUMBPRINT = ""


def verify_windows_authenticode(path: str, expected_thumbprint: str = "") -> tuple[bool, str]:
    """校验 Windows PE/EXE 的 Authenticode 数字签名。

    - 未配置 expected_thumbprint 时不拦截当前未签名个人构建（避免破坏正常升级）；
    - 一旦配置发布者证书指纹，则强制要求签名 Status == Valid 且 SignerCertificate.Thumbprint 完全匹配。
    """
    fp_want = re.sub(r"[^0-9a-fA-F]", "", str(expected_thumbprint or EXPECTED_SIGNER_THUMBPRINT or os.environ.get("FLOWCUE_SIGNER_THUMBPRINT") or "")).upper()
    if not fp_want:
        return True, "未启用强制代码签名校验（等待配置发布证书）"
    if os.name != "nt":
        return True, "非 Windows 平台跳过 Authenticode 校验"
    if not path or not os.path.isfile(path):
        return False, "待校验安装包文件不存在"
    ps_cmd = (
        "$sig = Get-AuthenticodeSignature -LiteralPath $env:FLOWCUE_VERIFY_TARGET; "
        "$fp = if ($sig.SignerCertificate) { $sig.SignerCertificate.Thumbprint } else { '' }; "
        "Write-Output ($sig.Status.ToString() + '|' + $fp)"
    )
    env = os.environ.copy()
    env["FLOWCUE_VERIFY_TARGET"] = os.path.abspath(path)
    try:
        kwargs = dict(capture_output=True, text=True, timeout=20, env=env)
        if hasattr(subprocess, "CREATE_NO_WINDOW"):
            kwargs["creationflags"] = subprocess.CREATE_NO_WINDOW
        proc = subprocess.run(
            ["powershell", "-NoProfile", "-NonInteractive", "-Command", ps_cmd],
            **kwargs,
        )
    except Exception as e:
        return False, f"Authenticode 签名校验执行失败：{e}"
    if proc.returncode != 0:
        return False, f"Authenticode 签名校验返回非零状态（{proc.returncode}）"
    line = (proc.stdout or "").strip().splitlines()[-1] if (proc.stdout or "").strip() else ""
    parts = line.split("|", 1)
    status = (parts[0] if parts else "").strip()
    actual_fp = re.sub(r"[^0-9a-fA-F]", "", parts[1] if len(parts) > 1 else "").upper()
    if status != "Valid":
        return False, f"安装包数字签名无效（Status={status or 'Unknown'}）"
    if actual_fp != fp_want:
        return False, "安装包签名证书指纹与官方发布证书不匹配"
    return True, f"Authenticode 签名校验通过（{actual_fp[:12]}...）"


def parse_version(v):
    """'v1.2.3' -> (1, 2, 3)；无法解析的部分按 0 处理。"""
    nums = re.findall(r"\d+", str(v or ""))
    t = tuple(int(n) for n in nums[:4])
    return t + (0,) * (3 - len(t)) if len(t) < 3 else t


def is_newer(remote, local=__version__):
    return parse_version(remote) > parse_version(local)


def _host_allowed(url):
    try:
        u = urlparse(url)
        host = (u.hostname or "").lower()
        return u.scheme == "https" and any(host == h or host.endswith("." + h) for h in ALLOWED_DOWNLOAD_HOSTS)
    except Exception:
        return False


def _digest_sha256(asset):
    """GitHub 资源的 digest 形如 'sha256:abcd...'；没有则返回空串。"""
    d = str(asset.get("digest") or "")
    if d.lower().startswith("sha256:"):
        h = d.split(":", 1)[1].strip().lower()
        if re.fullmatch(r"[0-9a-f]{64}", h):
            return h
    return ""


def _no_cache_headers(extra=None):
    hdrs = {
        "User-Agent": "FlowCue-Updater",
        "Cache-Control": "no-cache, no-store, max-age=0",
        "Pragma": "no-cache",
    }
    if extra:
        hdrs.update(extra)
    return hdrs


def _strip_html_tags(raw_html):
    text = re.sub(r"(?i)<br\s*/?>", "\n", str(raw_html or ""))
    text = re.sub(r"(?i)</(p|li|h[1-6]|div|tr)>", "\n", text)
    text = re.sub(r"<[^>]+>", "", text)
    text = html.unescape(text)
    lines = [ln.rstrip() for ln in text.splitlines()]
    return re.sub(r"\n{3,}", "\n\n", "\n".join(lines)).strip()


def _apply_api_release_data(res, data):
    tag = str(data.get("tag_name") or "").strip()
    newer = is_newer(tag, __version__)
    res.update(
        ok=True,
        version=tag.lstrip("vV"),
        notes=data.get("body") or "",
        page_url=data.get("html_url") or (f"{RELEASES_BASE_URL}/tag/{tag}" if tag else RELEASES_PAGE_URL),
        remote_newer=newer,
    )
    for a in data.get("assets", []) or []:
        aname = a.get("name", "")
        if SETUP_RE.match(aname) and not res["url"]:
            res.update(
                url=a.get("browser_download_url", ""),
                size=a.get("size", 0),
                name=aname,
                sha256=_digest_sha256(a),
                asset_id=a.get("id", 0),
            )
        elif EXT_RE.match(aname):
            res.update(
                ext_url=a.get("browser_download_url", ""),
                ext_size=a.get("size", 0),
                ext_name=aname,
                ext_sha256=_digest_sha256(a),
                ext_asset_id=a.get("id", 0),
            )
    res["has_update"] = newer and bool(res["url"])
    if newer and not res["url"]:
        res["error"] = "发现新版本，但发布页没有安装包（FlowCue-Setup-*.exe）。"
    return res


def _fetch_latest_via_api(trust_env: bool):
    """通过 GitHub API 获取最新正式版；返回 (release_dict|None, err_str)。"""
    last_err = ""
    sess = requests.Session()
    sess.trust_env = trust_env
    try:
        headers = _no_cache_headers({"Accept": "application/vnd.github+json"})
        r = None
        for attempt in range(2):
            try:
                api_url = f"{API_URL}?_t={int(time.time())}"
                r = sess.get(api_url, timeout=(10, 20), headers=headers)
                if r.status_code < 500:
                    break
                last_err = f"HTTP {r.status_code}"
            except Exception as e:
                r = None
                last_err = str(e)
            if attempt == 0:
                time.sleep(1.0)
        if r is None:
            return None, last_err or "API 请求失败"
        if r.status_code in (403, 429):
            return None, f"HTTP {r.status_code}（GitHub API 访问受限）"
        if r.status_code == 404:
            # 若 /releases/latest 尚未建立（例如仅存在历史发布），回退列表接口取最高正式版
            try:
                list_url = f"{RELEASES_LIST_API_URL}&_t={int(time.time())}"
                rl = sess.get(list_url, timeout=(10, 20), headers=headers)
                if rl.status_code == 200:
                    items = [
                        it for it in (rl.json() or [])
                        if isinstance(it, dict) and not it.get("draft") and not it.get("prerelease") and it.get("tag_name")
                    ]
                    if items:
                        items.sort(key=lambda x: parse_version(x.get("tag_name")), reverse=True)
                        return items[0], ""
                elif rl.status_code in (403, 429):
                    return None, f"HTTP {rl.status_code}（GitHub API 访问受限）"
            except Exception as e:
                return None, f"未找到已发布的版本（{e}）"
            return None, "未找到已发布的版本。"
        if r.status_code != 200:
            return None, f"GitHub 返回 HTTP {r.status_code}"
        return r.json(), ""
    except Exception as e:
        return None, str(e)
    finally:
        sess.close()


def _parse_expanded_assets_html(assets_html: str, tag: str):
    """解析 GitHub expanded_assets HTML，提取安装包与插件的下载链接及附近 SHA-256 摘要。"""
    repo_pat = re.escape(GITHUB_REPO)
    tag_pat = re.escape(tag)
    href_re = re.compile(
        rf'href="(/{repo_pat}/releases/download/{tag_pat}/([^"?#]+))"',
        re.IGNORECASE,
    )
    sha_re = re.compile(r"sha256:([0-9a-f]{64})", re.IGNORECASE)
    blocks = re.split(r"<li\b", str(assets_html or ""))
    parsed_assets = []
    for blk in blocks:
        m = href_re.search(blk)
        if not m:
            continue
        href, fname = m.group(1), m.group(2)
        sm = sha_re.search(blk)
        sha = sm.group(1).lower() if sm else ""
        parsed_assets.append({
            "name": fname,
            "browser_download_url": f"https://github.com{href}",
            "size": 0,
            "digest": f"sha256:{sha}" if sha else "",
            "id": 0,
        })
    if not parsed_assets:
        for m in href_re.finditer(str(assets_html or "")):
            href, fname = m.group(1), m.group(2)
            tail = assets_html[m.end():m.end() + 1200]
            sm = sha_re.search(tail)
            sha = sm.group(1).lower() if sm else ""
            parsed_assets.append({
                "name": fname,
                "browser_download_url": f"https://github.com{href}",
                "size": 0,
                "digest": f"sha256:{sha}" if sha else "",
                "id": 0,
            })
    return parsed_assets


def _fetch_latest_via_web(trust_env: bool):
    """通过 GitHub 网页端点获取最新正式版（完全绕开 api.github.com 60次/小时匿名 IP 限流）。"""
    sess = requests.Session()
    sess.trust_env = trust_env
    try:
        tag = ""
        body_notes = ""
        # 1) 优先请求 releases/latest JSON（无需 API 配额）
        try:
            rj = sess.get(
                RELEASES_PAGE_URL,
                timeout=(10, 20),
                allow_redirects=True,
                headers=_no_cache_headers({"Accept": "application/json"}),
            )
            if rj.status_code == 200:
                try:
                    jdata = rj.json()
                    tag = str(jdata.get("tag_name") or "").strip()
                except Exception:
                    tag = ""
        except Exception:
            pass

        # 2) 若 JSON 不可用，读取 302 重定向 Location 中的 /releases/tag/<tag>
        if not tag:
            rr = sess.get(
                RELEASES_PAGE_URL,
                timeout=(10, 20),
                allow_redirects=False,
                headers=_no_cache_headers(),
            )
            loc = str(rr.headers.get("Location") or "").strip()
            tm = re.search(r"/releases/tag/([^/?#]+)", loc)
            if tm:
                tag = tm.group(1).strip()
        if not tag:
            return None, "网页端未能解析出最新版本号"

        # 3) 拉取 expanded_assets 获取精确资源直链与 SHA-256
        assets_url = f"{RELEASES_BASE_URL}/expanded_assets/{tag}"
        ra = sess.get(assets_url, timeout=(10, 20), headers=_no_cache_headers())
        if ra.status_code != 200:
            return None, f"网页资源列表返回 HTTP {ra.status_code}"
        assets = _parse_expanded_assets_html(ra.text, tag)

        # 4) 尽力抓取发行说明正文（失败不影响版本检测与下载）
        try:
            rt = sess.get(f"{RELEASES_BASE_URL}/tag/{tag}", timeout=(6, 10), headers=_no_cache_headers())
            if rt.status_code == 200:
                mm = re.search(r'<div[^>]*class="[^"]*markdown-body[^"]*"[^>]*>(.*?)</div>', rt.text, re.DOTALL | re.IGNORECASE)
                if mm:
                    body_notes = _strip_html_tags(mm.group(1))
        except Exception:
            pass

        return {
            "tag_name": tag,
            "body": body_notes,
            "html_url": f"{RELEASES_BASE_URL}/tag/{tag}",
            "assets": assets,
        }, ""
    except Exception as e:
        return None, str(e)
    finally:
        sess.close()


class CheckUpdateThread(QThread):
    """结果: finished_signal(dict) —— {ok, error, has_update, remote_newer, version, notes, url, size, name, sha256,
    asset_id, ext_url, ext_size, ext_name, ext_sha256, ext_asset_id, page_url, source}"""
    finished_signal = pyqtSignal(dict)

    def run(self):
        res = {
            "ok": False, "error": "", "has_update": False, "remote_newer": False, "source": "",
            "version": "", "notes": "", "url": "", "size": 0, "name": "", "sha256": "", "asset_id": 0,
            "ext_url": FALLBACK_EXT_URL, "ext_size": 0, "ext_name": "FlowCue-Extension.7z",
            "ext_sha256": "", "ext_asset_id": 0, "page_url": RELEASES_PAGE_URL,
        }
        errors = []
        attempts = [
            ("api", True, _fetch_latest_via_api),
            ("web", True, _fetch_latest_via_web),
            ("api_direct", False, _fetch_latest_via_api),
            ("web_direct", False, _fetch_latest_via_web),
        ]
        try:
            for src_name, trust_env, fetcher in attempts:
                data, err = fetcher(trust_env=trust_env)
                if data and data.get("tag_name"):
                    _apply_api_release_data(res, data)
                    res["source"] = src_name
                    break
                if err:
                    errors.append(f"{src_name}: {err}")
            if not res["ok"]:
                res["error"] = f"检查更新失败：{'；'.join(errors[-3:]) if errors else '无法连接 GitHub'}"
        except Exception as e:
            res["error"] = f"检查更新失败：{e}"
        self.finished_signal.emit(res)

class _Cancelled(Exception):
    pass


class _RouteSkip(Exception):
    """该线路不可用（4xx 等），无需重试，直接换下一条。"""


class DownloadUpdateThread(QThread):
    """可靠下载：多线路 + 自动重试 + 断点续传 + SHA-256 校验。

    线路顺序：GitHub 官方直连 → GitHub API 资源地址 → 忽略系统代理直连 → 镜像线路（仅当有 SHA-256 时）。
    VPN / 代理常见的 502 / 503 / 504 / 超时会自动重试并从已下载位置继续，不必从头开始。
    """
    progress_signal = pyqtSignal(int, int)      # downloaded, total
    finished_signal = pyqtSignal(bool, str)     # success, path_or_error
    status_signal = pyqtSignal(str)             # 当前线路 / 重试提示

    def __init__(self, url, name, expected_size=0, dest_path=None, sha256="", asset_id=0):
        super().__init__()
        self.url, self.name, self.expected_size = url, name, expected_size
        self.dest_path = dest_path
        self.sha256 = (sha256 or "").lower()
        self.asset_id = asset_id

    # ── 线路表 ──
    def _routes(self):
        routes = []
        if _host_allowed(self.url):
            routes.append(("GitHub 官方直连", self.url, {}, True, True))
        if self.asset_id:
            api = f"https://api.github.com/repos/{GITHUB_REPO}/releases/assets/{self.asset_id}"
            routes.append(("GitHub 资源接口", api, {"Accept": "application/octet-stream"}, True, True))
        if _host_allowed(self.url):
            routes.append(("官方直连（不使用系统代理）", self.url, {}, False, True))
        if self.sha256 and _host_allowed(self.url):
            for i, prefix in enumerate(MIRROR_PREFIXES, 1):
                routes.append((f"备用线路 {i}", prefix + self.url, {}, True, False))
        return routes

    def _sleep(self, seconds):
        end = time.time() + seconds
        while time.time() < end:
            if self.isInterruptionRequested():
                raise _Cancelled()
            time.sleep(0.2)

    def _sha256_of(self, path):
        h = hashlib.sha256()
        with open(path, "rb") as f:
            for chunk in iter(lambda: f.read(1024 * 1024), b""):
                h.update(chunk)
        return h.hexdigest()

    def _fetch_into(self, part, url, extra_headers, trust_env, host_check):
        """向 part 追加下载（支持断点续传）；失败抛异常。"""
        existing = os.path.getsize(part) if os.path.exists(part) else 0
        if self.expected_size and existing > self.expected_size:
            os.remove(part)
            existing = 0
        headers = {"User-Agent": "FlowCue-Updater"}
        headers.update(extra_headers)
        if existing:
            headers["Range"] = f"bytes={existing}-"
        sess = requests.Session()
        sess.trust_env = trust_env
        try:
            current_url = url
            r = None
            for _ in range(6):
                if host_check and not _host_allowed(current_url):
                    raise _RouteSkip("重定向到了不允许的域名")
                if urlparse(current_url).scheme.lower() != "https":
                    raise _RouteSkip("拒绝非 HTTPS 下载重定向")
                r_hop = sess.get(current_url, stream=True, timeout=(15, 60), headers=headers, allow_redirects=False)
                if r_hop.status_code in (301, 302, 303, 307, 308):
                    loc = (r_hop.headers.get("Location") or "").strip()
                    r_hop.close()
                    if not loc:
                        raise _RouteSkip("重定向响应缺少 Location")
                    current_url = urljoin(current_url, loc)
                    continue
                r = r_hop
                break
            if r is None:
                raise _RouteSkip("下载重定向次数过多")
            with r:
                if r.status_code == 416:      # 已下载位置无效：删掉从头来
                    os.remove(part)
                    raise RuntimeError("续传位置无效，将重新下载")
                if 400 <= r.status_code < 500:
                    raise _RouteSkip(f"HTTP {r.status_code}")
                r.raise_for_status()          # 5xx（含 504）→ 抛出，由外层重试
                resumed = existing > 0 and r.status_code == 206
                if existing and not resumed:  # 服务器不支持续传，从头写
                    existing = 0
                total = self.expected_size or (int(r.headers.get("Content-Length") or 0) + (existing if resumed else 0))
                done = existing
                with open(part, "ab" if resumed else "wb") as f:
                    for chunk in r.iter_content(256 * 1024):
                        if self.isInterruptionRequested():
                            raise _Cancelled()
                        if chunk:
                            f.write(chunk)
                            done += len(chunk)
                            self.progress_signal.emit(done, total)
        finally:
            sess.close()

    def _verify(self, part):
        size = os.path.getsize(part)
        if self.expected_size and size != self.expected_size:
            raise RuntimeError(f"文件大小不一致（{size} / {self.expected_size}）")
        if self.sha256 and self._sha256_of(part) != self.sha256:
            raise RuntimeError("SHA-256 校验失败，文件可能损坏或被篡改")
        if str(self.name or "").lower().endswith(".exe"):
            sig_ok, sig_msg = verify_windows_authenticode(part)
            if not sig_ok:
                raise RuntimeError(f"数字签名校验失败：{sig_msg}")

    def run(self):
        if self.dest_path:
            dest = self.dest_path
            os.makedirs(os.path.dirname(os.path.abspath(dest)), exist_ok=True)
        else:
            dest_dir = os.path.join(tempfile.gettempdir(), "FlowCue_update")
            os.makedirs(dest_dir, exist_ok=True)
            dest = os.path.join(dest_dir, os.path.basename(self.name))
        part = dest + ".part"

        routes = self._routes()
        if not routes:
            self.finished_signal.emit(False, "下载地址不在允许的域名范围内，已拒绝。")
            return

        errors = []
        try:
            for label, url, extra, trust_env, host_check in routes:
                skip_route = False
                for attempt in range(1, RETRIES_PER_ROUTE + 1):
                    if self.isInterruptionRequested():
                        raise _Cancelled()
                    self.status_signal.emit(f"正在下载（{label}，第 {attempt}/{RETRIES_PER_ROUTE} 次）…")
                    try:
                        self._fetch_into(part, url, extra, trust_env, host_check)
                        self._verify(part)
                        os.replace(part, dest)
                        self.finished_signal.emit(True, dest)
                        return
                    except _Cancelled:
                        raise
                    except _RouteSkip as e:
                        errors.append(f"{label}：{e}")
                        skip_route = True
                    except Exception as e:
                        msg = str(e)
                        # 校验失败 = 文件已不可信：删掉重来；其它错误保留 .part 以便续传
                        if "校验失败" in msg or "大小不一致" in msg:
                            try:
                                os.remove(part)
                            except OSError:
                                pass
                        if attempt == RETRIES_PER_ROUTE:
                            errors.append(f"{label}：{msg}")
                        else:
                            self.status_signal.emit(f"{label} 连接不稳定（{msg[:60]}），{2 * attempt} 秒后重试并继续下载…")
                            self._sleep(2 * attempt)
                            continue
                    if skip_route or attempt == RETRIES_PER_ROUTE:
                        break
        except _Cancelled:
            try:
                os.remove(part)
            except OSError:
                pass
            self.finished_signal.emit(False, "已取消")
            return
        try:
            os.remove(part)
        except OSError:
            pass
        detail = "；".join(errors[-4:]) if errors else "未知错误"
        self.finished_signal.emit(False, f"下载失败（已尝试全部线路）：{detail}")

def launch_installer(path):
    """启动安装包（静默覆盖安装，完成后自动重启软件）。调用后应立即退出本程序。"""
    flags = 0x00000008 | 0x00000200  # DETACHED_PROCESS | CREATE_NEW_PROCESS_GROUP
    subprocess.Popen([path, "/SILENT", "/SUPPRESSMSGBOXES", "/NORESTART", "/CLOSEAPPLICATIONS"],
                     creationflags=flags, close_fds=True)
