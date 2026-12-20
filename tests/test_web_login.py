import json
import shutil
import tempfile
import time

import pytest

from social_image_mcp.models import Platform  # noqa: F401  (keep module imports stable)
from scripts import web_login
from scripts.web_login import WebLoginManager, sync_browser_cookies, web_session_path


def test_web_session_path_maps_domains_and_rejects_non_web():
    root = Path_stub = None
    from pathlib import Path
    root = Path(".")
    assert web_session_path(root, "https://jkforum.net/p/1.html").name == "jkforum.net.json"
    assert web_session_path(root, "https://www.lcoser02.cc/x").name == "www.lcoser02.cc.json"
    assert web_session_path(root, "ftp://example.test/x") is None
    assert web_session_path(root, "not-a-url") is None


def test_login_manager_reports_saved_when_login_writes_state(tmp_path):
    saved_events = []

    async def fake_login(url, session, cancel, update, timeout):
        update("waiting", "请在浏览器窗口中登录站点。")
        time.sleep(0.1)
        session.write_text('{"cookies": [{"name": "sid"}]}', encoding="utf-8")
        saved_events.append(url)

    manager = WebLoginManager(root=tmp_path, login=fake_login, timeout_seconds=2)
    url = "https://example.test/thread"
    status = manager.start(url)
    assert status["ok"] is True
    deadline = time.monotonic() + 5
    while time.monotonic() < deadline and status.get("state") != "saved":
        time.sleep(0.2)
        status = manager.status(url)
    assert status["state"] == "saved"
    assert status["session_available"] is True
    assert saved_events == [url]


def test_login_manager_fails_without_saved_state(tmp_path):
    async def fake_login(url, session, cancel, update, timeout):
        update("waiting", "等待登录。")  # writes nothing

    manager = WebLoginManager(root=tmp_path, login=fake_login, timeout_seconds=1)
    url = "https://example.test/thread"
    manager.start(url)
    deadline = time.monotonic() + 5
    status = {"state": "opening"}
    while time.monotonic() < deadline and status.get("state") != "failed":
        time.sleep(0.2)
        status = manager.status(url)
    assert status["state"] == "failed"
    assert status["session_available"] is False


def test_login_manager_rejects_invalid_urls(tmp_path):
    manager = WebLoginManager(root=tmp_path, login=lambda *a, **k: None)
    status = manager.start("not-a-url")
    assert status["ok"] is False and status["state"] == "invalid"


def _fake_edge_profile(monkeypatch, tmp_path, rows):
    """One Edge profile whose cookie rows are encrypted the way Edge does it."""
    import base64
    import json
    import os
    import sqlite3

    win32crypt = pytest.importorskip("win32crypt")
    AESGCM = pytest.importorskip("cryptography.hazmat.primitives.ciphers.aead").AESGCM
    aes_key = os.urandom(32)
    user_data = tmp_path / "local" / "Microsoft" / "Edge" / "User Data"
    (user_data / "Default" / "Network").mkdir(parents=True)
    (user_data / "Local State").write_text(json.dumps({"os_crypt": {
        "encrypted_key": base64.b64encode(b"DPAPI" + win32crypt.CryptProtectData(aes_key)).decode(),
    }}), encoding="utf-8")

    def seal(value: bytes, scheme: bytes = b"v10") -> bytes:
        nonce = os.urandom(12)
        return scheme + nonce + AESGCM(aes_key).encrypt(nonce, value, None)

    database = user_data / "Default" / "Network" / "Cookies"
    db = sqlite3.connect(database)
    db.execute("CREATE TABLE cookies (host_key TEXT, name TEXT, value TEXT, encrypted_value BLOB, path TEXT, "
               "expires_utc INTEGER, is_secure INTEGER, is_httponly INTEGER, samesite INTEGER)")
    db.executemany("INSERT INTO cookies VALUES (?,?,?,?,?,?,?,?,?)",
                   [(host_key, name, "", seal(value.encode(), scheme), "/", 0, 1, 1, 1)
                    for host_key, name, value, scheme in rows])
    db.commit()
    db.close()
    monkeypatch.setenv("LOCALAPPDATA", str(tmp_path / "local"))
    monkeypatch.setattr(tempfile, "gettempdir", lambda: str(tmp_path))
    return database


def test_browser_sync_imports_the_cookies_the_site_is_sent(monkeypatch, tmp_path):
    """A browser sends a page its host cookies and those of the parent
    domains, which is where login cookies usually live; siblings stay out."""
    _fake_edge_profile(monkeypatch, tmp_path, [
        (".site.test", "auth", "secret-auth", b"v10"),
        ("www.site.test", "sid", "secret-sid", b"v11"),
        ("api.site.test", "api-only", "not-for-this-page", b"v10"),
        ("notsite.test", "unrelated", "not-for-this-page", b"v10"),
    ])
    result = sync_browser_cookies(tmp_path, "https://www.site.test/gallery?page=2")

    assert result["ok"] is True and result["state"] == "saved"
    assert result["message"].startswith("已从 Edge 导入 2 条站点 Cookie")
    saved = json.loads((tmp_path / ".cache" / "web-sessions" / "www.site.test.json").read_text(encoding="utf-8"))
    assert {(cookie["domain"], cookie["name"], cookie["value"]) for cookie in saved["cookies"]} == {
        (".site.test", "auth", "secret-auth"), ("www.site.test", "sid", "secret-sid"),
    }


def test_browser_sync_does_not_call_cookies_missing_when_the_browser_holds_the_database(monkeypatch, tmp_path):
    database = _fake_edge_profile(monkeypatch, tmp_path, [
        ("www.site.test", "auth", "secret-auth", b"v10"),
    ])

    def locked(*args, **kwargs):
        raise PermissionError(13, "Permission denied")

    monkeypatch.setattr(shutil, "copyfile", locked)
    result = sync_browser_cookies(tmp_path, "https://www.site.test/")

    assert result["ok"] is False
    assert "正在运行" in result["message"] and "后台进程" in result["message"]
    assert "没有" not in result["message"]
    assert not (tmp_path / ".cache" / "web-sessions" / "www.site.test.json").exists()
    assert database.is_file()


def test_browser_sync_names_app_bound_encryption_instead_of_reporting_no_cookies(monkeypatch, tmp_path):
    _fake_edge_profile(monkeypatch, tmp_path, [
        (".site.test", "auth", "unreadable-outside-the-browser", b"v20"),
        ("www.site.test", "sid", "unreadable-outside-the-browser", b"v20"),
    ])
    result = sync_browser_cookies(tmp_path, "https://www.site.test/")

    assert result["ok"] is False
    assert "应用绑定加密" in result["message"] and "2 条" in result["message"]
    assert "没有" not in result["message"] and "关闭" not in result["message"]


def test_browser_sync_reports_a_site_never_logged_into(monkeypatch, tmp_path):
    _fake_edge_profile(monkeypatch, tmp_path, [
        ("other.test", "auth", "secret", b"v10"),
    ])
    result = sync_browser_cookies(tmp_path, "https://www.site.test/")

    assert result["ok"] is False
    assert "没有 www.site.test 的记录" in result["message"]


def test_browser_sync_leaves_no_copy_of_the_cookie_database_behind(monkeypatch, tmp_path):
    _fake_edge_profile(monkeypatch, tmp_path, [
        ("www.site.test", "auth", "secret-auth", b"v10"),
    ])
    sync_browser_cookies(tmp_path, "https://www.site.test/")
    sync_browser_cookies(tmp_path, "https://other.test/")

    assert list(tmp_path.glob("cookie-import-*.db")) == []


def test_extension_import_saves_the_site_cookies_as_a_storage_state(tmp_path):
    """The browser extension reports what the browser's cookie API returns for
    one site; it becomes the same storage state the login window saves."""
    result = web_login.import_extension_cookies(tmp_path, "http://app.localhost:8080/gallery", [
        {"name": "sid", "value": "secret-sid", "domain": "app.localhost", "path": "/", "hostOnly": True,
         "secure": False, "httpOnly": True, "sameSite": "lax", "session": True, "storeId": "0"},
        {"name": "auth", "value": "secret-auth", "domain": "localhost", "path": "/", "secure": True,
         "httpOnly": True, "sameSite": "no_restriction", "expirationDate": 4102444800.5},
        {"name": "old", "value": "expired-long-ago", "domain": "app.localhost", "path": "/", "secure": False,
         "httpOnly": False, "sameSite": "unspecified", "expirationDate": 1.0},
        {"name": "stray", "value": "not-for-this-page", "domain": "notsite.localhost", "path": "/"},
    ])

    assert result["ok"] is True and result["state"] == "saved" and result["count"] == 2
    assert "导入 2 条站点 Cookie" in result["message"]
    saved = json.loads((tmp_path / ".cache" / "web-sessions" / "app.localhost_8080.json").read_text(encoding="utf-8"))
    assert saved == {"cookies": [
        {"name": "sid", "value": "secret-sid", "domain": "app.localhost", "path": "/", "expires": -1,
         "httpOnly": True, "secure": False, "sameSite": "Lax"},
        {"name": "auth", "value": "secret-auth", "domain": "localhost", "path": "/", "expires": 4102444800.5,
         "httpOnly": True, "secure": True, "sameSite": "None"},
    ], "origins": []}


def test_extension_import_refuses_what_it_cannot_store(tmp_path):
    assert web_login.import_extension_cookies(tmp_path, "not-a-url", [{"name": "auth"}])["state"] == "invalid"
    for broken in ({"name": "auth"}, [{"value": "no-name", "domain": "www.site.test", "path": "/"}]):
        result = web_login.import_extension_cookies(tmp_path, "https://www.site.test/", broken)
        assert result["ok"] is False and "格式" in result["message"]
    too_many = web_login.import_extension_cookies(
        tmp_path, "https://www.site.test/",
        [{"name": f"c{i}", "value": "x", "domain": "www.site.test", "path": "/"}
         for i in range(web_login.MAX_IMPORT_COOKIES + 1)])
    assert too_many["ok"] is False and "过多" in too_many["message"]
    foreign = web_login.import_extension_cookies(tmp_path, "https://www.site.test/", [
        {"name": "auth", "value": "x", "domain": "other.test", "path": "/"}])
    assert foreign["ok"] is False and "没有" in foreign["message"]
    assert not (tmp_path / ".cache" / "web-sessions").exists()


def test_page_sees_when_the_extension_has_delivered_the_sync_it_asked_for(monkeypatch, tmp_path):
    monkeypatch.setattr(web_login, "sync_browser_cookies", lambda root, url: {
        "ok": False, "state": "failed", "message": "Edge 正在运行", "extension_needed": True})
    manager = WebLoginManager(root=tmp_path)
    assert manager.extension_status()["pending"] is None

    assert manager.sync_browser_cookies("https://www.site.test/gallery")["extension_needed"] is True
    # The extension asks what is being waited for; its asking is what tells
    # the page that it is installed.
    answer = manager.extension_status(mark_seen=True)
    assert answer["extension"] == str(web_login.EXTENSION_DIR)
    assert answer["pending"]["url"] == "https://www.site.test/gallery"
    shown = manager.status("https://www.site.test/another-page")
    assert shown["extension_seen_at"] is not None and shown["imported_at"] is None
    # The app restarts more often than the browser, which announces itself
    # only when it starts.
    assert WebLoginManager(root=tmp_path).extension_seen_at == pytest.approx(answer["seen_at"])

    manager.import_browser_cookies("https://www.site.test/", [
        {"name": "auth", "value": "secret", "domain": ".site.test", "path": "/",
         "secure": True, "httpOnly": True, "sameSite": "lax", "session": True}])
    shown = manager.status("https://www.site.test/another-page")
    assert shown["imported_count"] == 1 and shown["imported_at"] is not None and shown["state"] == "saved"
    assert manager.extension_status()["pending"] is None  # answered; nothing is waited for
