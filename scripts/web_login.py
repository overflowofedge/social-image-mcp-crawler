"""Site login for custom webpages ("其他平台").

Many forums and gallery sites show their full content only to logged-in
members. This module keeps one Playwright storage state per site domain: the
user logs in inside a visible browser window once, the cookies/localStorage
are saved under ``.cache/web-sessions/<domain>.json``, and the webpage
extractor attaches that state to every render of the same domain afterwards.
"""
from __future__ import annotations

import asyncio
import json
import os
import re
import shutil
import sqlite3
import threading
import time
import uuid
from pathlib import Path
from typing import Any, Callable
from urllib.parse import urlparse

ROOT = Path(__file__).resolve().parents[1]
# The bundled browser extension (see extension/README.md): the only way to
# reach a site session while the browser stays open.
EXTENSION_DIR = ROOT / "extension"
# Sent by the extension on its own requests: the service worker's carry no
# origin of their own, unlike the popup's.
EXTENSION_HEADER = "X-Collector-Extension"
MAX_IMPORT_COOKIES = 500


def web_session_path(root: Path, url: str) -> Path | None:
    """Map a site URL to its storage-state file, or None for non-web input."""
    candidate = url if "://" in url else f"https://{url}"
    parsed = urlparse(candidate)
    netloc = (parsed.netloc or "").lower()
    host = netloc.split(":", 1)[0]
    if not netloc or parsed.scheme not in {"http", "https"}:
        return None
    # Bare words are not domains; every real site has a dot (or is localhost).
    if "." not in host and host not in {"localhost"}:
        return None
    safe = re.sub(r"[^a-z0-9.\-]+", "_", netloc)[:80] or "site"
    return Path(root) / ".cache" / "web-sessions" / f"{safe}.json"


def sync_browser_cookies(root: Path, url: str) -> dict:
    """Import the site session from the user's own Chromium browser profile.

    Many fan sites enforce a single login per account: logging in inside the
    app window kicks the user out of their own browser and vice versa. Reading
    the browser's cookie database instead means the app shares the exact
    session the user already has — no second login, no kicking.

    The browser has to be fully closed: it keeps its cookie database opened
    for its own use only, so not even a read-only copy can be taken while it
    runs. Cookies sealed with the browser's app-bound key cannot be opened by
    any other program either; both cases are reported as what they are.
    """
    import base64
    import tempfile

    session = web_session_path(root, url)
    if session is None:
        return {"ok": False, "state": "invalid",
                "message": "请先在输入框填写完整 http(s) 网址，再同步浏览器登录状态。"}
    host = (urlparse(url).hostname or "").lower()

    local = os.getenv("LOCALAPPDATA", "")
    sources = [
        ("Edge", Path(local) / "Microsoft/Edge/User Data"),
        ("Chrome", Path(local) / "Google/Chrome/User Data"),
    ]
    errors: list[str] = []
    locked = False
    for browser_name, user_data in sources:
        if not user_data.is_dir():
            errors.append(f"{browser_name} 未安装")
            continue
        local_state = user_data / "Local State"
        if not local_state.is_file():
            errors.append(f"{browser_name} 缺少 Local State")
            continue
        try:
            state = json.loads(local_state.read_text(encoding="utf-8"))
            encrypted_key = base64.b64decode(state["os_crypt"]["encrypted_key"])
        except Exception as exc:  # noqa: BLE001
            errors.append(f"{browser_name} Local State 读取失败: {exc}")
            continue

        import win32crypt
        try:
            aes_key = win32crypt.CryptUnprotectData(encrypted_key[5:])[1]
        except Exception as exc:  # noqa: BLE001
            errors.append(f"{browser_name} Cookie 密钥解密失败: {exc}")
            continue

        from cryptography.hazmat.primitives.ciphers.aead import AESGCM

        def decrypt_value(blob: bytes) -> str:
            if not blob:
                return ""
            if blob[:3] in (b"v10", b"v11"):
                nonce, ciphertext = blob[3:15], blob[15:]
                try:
                    decrypted = AESGCM(aes_key).decrypt(nonce, ciphertext, None)
                    return decrypted.decode("utf-8", errors="replace")
                except Exception:
                    return ""
            try:
                return win32crypt.CryptUnprotectData(blob)[1].decode("utf-8", errors="replace")
            except Exception:
                return ""

        cookies: list[dict[str, Any]] = []
        readable = False  # a profile database was copied and read
        held = False      # a profile database is kept open by the browser
        site_rows = 0     # cookies the browser would send to this site
        app_bound = 0     # ... of those, sealed with the browser's app-bound key
        profiles = [entry for entry in user_data.iterdir() if entry.is_dir()
                    and (entry.name == "Default" or entry.name.startswith("Profile"))]
        for profile in profiles:
            database = profile / "Network" / "Cookies"
            if not database.is_file():
                database = profile / "Cookies"
            if not database.is_file():
                continue
            temporary = Path(tempfile.gettempdir()) / f"cookie-import-{abs(hash(str(database))) % 100000}.db"
            try:
                shutil.copyfile(database, temporary)
            except PermissionError:
                held = True
                continue
            try:
                db = sqlite3.connect(str(temporary))
                try:
                    rows = db.execute(
                        "SELECT host_key, name, value, encrypted_value, path, expires_utc, "
                        "is_secure, is_httponly, samesite FROM cookies"
                    ).fetchall()
                finally:
                    db.close()
            except sqlite3.Error as exc:
                errors.append(f"{browser_name} Cookie 数据库读取失败: {exc}")
                continue
            finally:
                # The copy holds every account the user is logged into.
                temporary.unlink(missing_ok=True)
            readable = True
            for host_key, name, value, encrypted, path, expires_utc, secure, httponly, samesite in rows:
                if not _cookie_is_sent_to(str(host_key or ""), host):
                    continue
                site_rows += 1
                if not value:
                    value = decrypt_value(encrypted or b"")
                if not value:
                    app_bound += int((encrypted or b"")[:3] == b"v20")
                    continue
                cookies.append({
                    "name": name, "value": value, "domain": host_key,
                    "path": path or "/",
                    "expires": _filetime_to_seconds(expires_utc),
                    "secure": bool(secure), "httpOnly": bool(httponly),
                    "sameSite": {"1": "Lax", "2": "Strict"}.get(str(samesite), "Lax"),
                })
        if cookies:
            _write_session(session, cookies)
            return {"ok": True, "state": "saved",
                    "message": f"已从 {browser_name} 导入 {len(cookies)} 条站点 Cookie。可直接重新运行采集。",
                    "session_available": True, "domain": session.stem, "count": len(cookies)}
        # Report each outcome as what it is: a database that could not be
        # opened says nothing about whether the site is in it.
        if held:
            locked = True
            errors.append(
                f"{browser_name} 正在运行，它的 Cookie 数据库不允许其他程序读取。请先关闭全部 {browser_name} 窗口后重试；"
                f"若仍提示被占用，说明 {browser_name} 还有后台进程（“启动加速”或“关闭后继续运行后台扩展和应用”），"
                f"可在任务管理器中结束全部 {browser_name} 进程后再试。"
            )
        if site_rows and app_bound == site_rows:
            errors.append(
                f"{browser_name} 为该站点的 {site_rows} 条 Cookie 使用了“应用绑定加密”，"
                "这是浏览器有意设置的保护，浏览器之外的程序无法解密。"
            )
        elif site_rows:
            errors.append(f"{browser_name} 中该站点的 {site_rows} 条 Cookie 未能解密。")
        elif readable:
            errors.append(f"{browser_name} 的 Cookie 数据库中没有 {host} 的记录；请先在本机 {browser_name} 里登录该站点。")
    detail = "；".join(dict.fromkeys(errors)) or "未找到可读取的浏览器 Cookie 数据库。"
    advice = "请改用“登录当前站点”在窗口内登录一次"
    if locked:
        advice = ("请到浏览器里点“采集器登录同步”扩展完成同步（浏览器开着即可，安装方法见应用页面）；"
                  "或改用“登录当前站点”在窗口内登录一次，或完全关闭浏览器后重试")
    return {"ok": False, "state": "failed",
            "message": f"未能从本机浏览器导入 {host} 的登录状态：{detail}。{advice}。",
            "session_available": False, "domain": host,
            # The profile cannot be read while the browser runs: its extension
            # hands the same session over instead.
            "extension_needed": locked}


def _cookie_is_sent_to(host_key: str, url_host: str) -> bool:
    """Whether a browser sends this cookie to a page at ``url_host``.

    Login cookies are usually set on the registrable domain (``.site.cc``)
    while the address bar shows ``www.site.cc``; looking for the full host
    alone drops exactly those and keeps the sibling subdomains.
    """
    domain = host_key.lstrip(".")
    return bool(domain) and (url_host == domain or url_host.endswith("." + domain))


def _write_session(session: Path, cookies: list[dict]) -> None:
    """Replace the saved site session with these cookies, as one file swap."""
    session.parent.mkdir(parents=True, exist_ok=True)
    payload = {"cookies": cookies, "origins": []}
    temporary = session.with_suffix(session.suffix + ".tmp")
    temporary.write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")
    os.replace(temporary, session)


def extension_cookies(url: str, cookies: Any) -> list[dict]:
    """Turn what the browser's cookie API returned for ``url`` into the
    storage-state cookies Playwright loads.

    The browser has already decided which cookies this page is sent (host
    cookies and those of the parent domains); anything else in the payload
    is not this site's and is left out.
    """
    if not isinstance(cookies, list):
        raise ValueError("Cookie 列表格式无效。")
    if len(cookies) > MAX_IMPORT_COOKIES:
        raise ValueError(f"Cookie 数量过多（{len(cookies)} 条）。")
    host = (urlparse(url).hostname or "").lower()
    saved: list[dict] = []
    for cookie in cookies:
        if (not isinstance(cookie, dict) or not isinstance(cookie.get("name"), str) or not cookie["name"]
                or not isinstance(cookie.get("value"), str) or not isinstance(cookie.get("domain"), str)):
            raise ValueError("Cookie 条目格式无效。")
        if not _cookie_is_sent_to(cookie["domain"], host):
            continue
        expires = cookie.get("expirationDate")
        if cookie.get("session") or isinstance(expires, bool) or not isinstance(expires, (int, float)):
            expires = -1
        elif expires <= time.time():
            continue  # gone from the browser already
        secure = bool(cookie.get("secure"))
        same_site = str(cookie.get("sameSite") or "").lower()
        if same_site == "no_restriction" and not secure:
            same_site = "lax"  # SameSite=None only exists for Secure cookies
        saved.append({
            "name": cookie["name"], "value": cookie["value"], "domain": cookie["domain"],
            "path": str(cookie.get("path") or "/"), "expires": expires,
            "httpOnly": bool(cookie.get("httpOnly")), "secure": secure,
            "sameSite": {"strict": "Strict", "no_restriction": "None"}.get(same_site, "Lax"),
        })
    return saved


def import_extension_cookies(root: Path, url: str, cookies: Any) -> dict:
    """Save the site session the browser extension read from an open browser."""
    session = web_session_path(root, url)
    if session is None:
        return {"ok": False, "state": "invalid",
                "message": "站点地址无效，无法保存浏览器同步来的登录状态。"}
    try:
        saved = extension_cookies(url, cookies)
    except ValueError as exc:
        return {"ok": False, "state": "failed", "message": f"浏览器扩展发来的数据无效：{exc}"}
    if not saved:
        host = (urlparse(url).hostname or "").lower()
        return {"ok": False, "state": "failed",
                "message": f"浏览器里没有 {host} 的 Cookie；请先在这个浏览器里打开并登录该站点。",
                "session_available": False, "domain": session.stem}
    _write_session(session, saved)
    return {"ok": True, "state": "saved",
            "message": f"已从浏览器导入 {len(saved)} 条站点 Cookie。可直接重新运行采集。",
            "session_available": True, "domain": session.stem, "count": len(saved)}


def _filetime_to_seconds(value) -> int:
    """Chromium stores cookie expiry as Windows FILETIME (100ns since 1601)."""
    try:
        filetime = int(value or 0)
    except (TypeError, ValueError):
        return -1
    if filetime <= 0:
        return -1
    seconds = filetime / 10_000_000 - 11644473600
    return int(seconds) if seconds > 0 else -1


def _launch_options() -> dict[str, Any]:
    options: dict[str, Any] = {"headless": False}  # the user must interact
    executable = os.getenv("DOUYIN_BROWSER_PATH") or os.getenv("MEDIA_CRAWLER_BROWSER_PATH")
    if executable and Path(executable).is_file():
        options["executable_path"] = executable
    elif os.getenv("DOUYIN_BROWSER_CHANNEL") or os.getenv("BROWSER_CHANNEL"):
        options["channel"] = os.getenv("DOUYIN_BROWSER_CHANNEL") or os.getenv("BROWSER_CHANNEL")
    return options


async def _atomic_save(context: Any, session: Path) -> bool:
    temporary = session.with_suffix(session.suffix + ".tmp")
    try:
        await context.storage_state(path=str(temporary))
        os.replace(temporary, session)
        return True
    except Exception:
        return False


class WebLoginManager:
    """One interactive site login at a time; closing the window saves it."""

    def __init__(self, root: Path = ROOT, login: Callable | None = None, timeout_seconds: float | None = None):
        self.root = Path(root)
        self.login = login or self._login_window
        self.timeout = float(timeout_seconds or os.getenv("WEB_LOGIN_TIMEOUT_SECONDS", "300"))
        self._lock = threading.RLock()
        self._jobs: dict[str, dict] = {}
        self._cancel: dict[str, threading.Event] = {}
        # What the browser extension delivered, per session file, and the
        # sync the page is still waiting for.
        self._imported: dict[str, dict] = {}
        self._pending: dict | None = None
        # The app restarts more often than the browser, which announces
        # itself only when it starts: the last contact is kept on disk.
        self.extension_seen_at: float | None = None
        try:
            self.extension_seen_at = float(json.loads(
                (self.root / ".cache" / "extension-seen.json").read_text(encoding="utf-8"))["seen"])
        except (OSError, ValueError, KeyError, TypeError):
            pass

    def status(self, url: str) -> dict:
        session = web_session_path(self.root, url)
        if session is None:
            return {"ok": False, "state": "invalid",
                    "message": "请先在输入框填写完整 http(s) 网址，再登录站点。"}
        with self._lock:
            job = self._jobs.get(session.stem)
            data = dict(job) if job else {
                "state": "saved" if session.is_file() else "login_required",
                "message": "已保存站点登录状态。" if session.is_file() else "这个站点还没有保存登录状态。",
            }
            imported = self._imported.get(session.stem)
        data["ok"] = True
        data["session_available"] = session.is_file()
        data["domain"] = session.stem
        data["imported_at"] = imported["at"] if imported else None
        data["imported_count"] = imported["count"] if imported else None
        data["extension_seen_at"] = self.extension_seen_at
        return data

    def start(self, url: str) -> dict:
        session = web_session_path(self.root, url)
        if session is None:
            return {"ok": False, "state": "invalid",
                    "message": "请先在输入框填写完整 http(s) 网址，再登录站点。"}
        with self._lock:
            job = self._jobs.get(session.stem)
            if job and job.get("state") in {"opening", "waiting", "saving"}:
                return dict(job)
            task_id = uuid.uuid4().hex
            cancel = threading.Event()
            self._cancel[session.stem] = cancel
            self._jobs[session.stem] = {"state": "opening", "message": "正在打开浏览器…",
                                        "url": url, "task_id": task_id}
            thread = threading.Thread(target=self._run, args=(url, session, cancel), daemon=True)
            thread.start()
            return self.status(url)

    def sync_browser_cookies(self, url: str) -> dict:
        """Import the site session from the user's own browser profile."""
        result = sync_browser_cookies(Path(self.root), url)
        session = web_session_path(Path(self.root), url)
        if session is not None:
            # Remember what was asked for: when the profile itself cannot be
            # read, the browser extension picks the request up from here.
            self._pending = {"url": url, "domain": session.stem, "at": time.time()}
        return result

    def extension_status(self, mark_seen: bool = False) -> dict:
        """Answer the browser extension: where it lives and what is awaited.

        Only the extension's own request sets ``mark_seen``; the page asks
        too (for the folder to load) without counting as the extension.
        """
        if mark_seen:
            self.extension_seen_at = time.time()
            marker = self.root / ".cache" / "extension-seen.json"
            try:
                marker.parent.mkdir(parents=True, exist_ok=True)
                marker.write_text(json.dumps({"seen": self.extension_seen_at}), encoding="utf-8")
            except OSError:
                pass
        pending = self._pending
        if pending and time.time() - pending["at"] > 600:
            pending = self._pending = None  # nobody is waiting that long
        return {"ok": True, "extension": str(EXTENSION_DIR), "pending": dict(pending) if pending else None,
                "seen": self.extension_seen_at is not None, "seen_at": self.extension_seen_at}

    def import_browser_cookies(self, url: str, cookies: Any) -> dict:
        """Save what the browser extension read for ``url`` in the open browser."""
        result = import_extension_cookies(Path(self.root), url, cookies)
        if result.get("state") == "saved":
            with self._lock:
                self._imported[result["domain"]] = {"at": time.time(), "count": result["count"]}
                pending = self._pending
                if pending and pending["domain"] == result["domain"]:
                    self._pending = None  # delivered; the page can stop waiting
        return result

    def close(self, url: str, only_if_saved: bool = False) -> dict:
        """Ask an active login window to finish saving and close itself.

        Called when a collection starts (login already captured) and again
        when it ends, so no stray window lingers after the job is done.
        """
        session = web_session_path(self.root, url)
        if session is None:
            return {"ok": False, "state": "invalid", "message": "网址无效。"}
        with self._lock:
            job = self._jobs.get(session.stem)
            active = bool(job and job.get("state") in {"opening", "waiting", "saving"})
        if not active or (only_if_saved and not session.is_file()):
            return self.status(url)
        self._cancel[session.stem].set()
        return self.status(url)

    def _update(self, key: str, state: str, message: str) -> None:
        with self._lock:
            job = self._jobs.get(key)
            if job is not None:
                job.update(state=state, message=message)

    def _run(self, url: str, session: Path, cancel: threading.Event) -> None:
        key = session.stem
        session.parent.mkdir(parents=True, exist_ok=True)

        def update(state: str, message: str) -> None:
            self._update(key, state, message)

        try:
            asyncio.run(self.login(url, session, cancel, update, self.timeout))
            if session.is_file():
                update("saved", "站点登录状态已保存，窗口已关闭。重新运行采集即可获取登录后的内容。")
            else:
                update("failed", "未检测到登录变化；请在浏览器窗口完成登录后再关闭它。")
        except Exception as exc:
            update("failed", f"站点登录失败：{exc}")

    async def _login_window(self, url: str, session: Path, cancel: threading.Event,
                            update: Callable[[str, str], None], timeout: float) -> None:
        try:
            from playwright.async_api import async_playwright
        except ModuleNotFoundError as exc:
            if exc.name not in {"playwright", "playwright.async_api"}:
                raise
            raise RuntimeError("浏览器采集依赖 Playwright 未安装；请重新运行 安装桌面版.bat。") from exc

        session.parent.mkdir(parents=True, exist_ok=True)
        async with async_playwright() as playwright:
            browser = await playwright.chromium.launch(**_launch_options())
            context_options: dict[str, Any] = {"viewport": {"width": 1440, "height": 1000}}
            if session.is_file():
                context_options["storage_state"] = str(session)
            context = await browser.new_context(**context_options)
            page = await context.new_page()
            try:
                await page.goto(url, wait_until="domcontentloaded", timeout=30_000)
            except Exception as exc:
                update("waiting", f"站点页面加载较慢或被拦（{str(exc)[:60]}）；仍可在窗口中继续操作。")
            update("waiting", "请在浏览器窗口中登录站点；登录状态会实时保存，开始采集后窗口会自动关闭。")
            deadline = time.monotonic() + timeout
            last_save = 0.0
            while time.monotonic() < deadline and not cancel.is_set():
                await asyncio.sleep(2)
                if not browser.is_connected() or not context.pages:
                    break
                if time.monotonic() - last_save >= 2:
                    await _atomic_save(context, session)
                    last_save = time.monotonic()
            update("saving", "正在保存站点登录状态并关闭浏览器窗口。")
            await _atomic_save(context, session)
            try:
                await browser.close()
            except Exception:
                pass
