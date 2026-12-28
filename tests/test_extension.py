import asyncio
import json
import os
import shutil
import subprocess
from pathlib import Path

import pytest

from scripts import web_login

EXTENSION = web_login.EXTENSION_DIR

# Site address -> every origin the extension asks the browser for.
SITES = {
    "https://www.lcoser02.cc/179248.html": [
        "https://www.lcoser02.cc/*", "https://lcoser02.cc/*",
        "http://www.lcoser02.cc/*", "http://lcoser02.cc/*"],
    "https://lcoser02.cc/": ["https://lcoser02.cc/*", "http://lcoser02.cc/*"],
    "https://forum.example.co.uk/thread": [
        "https://forum.example.co.uk/*", "https://example.co.uk/*",
        "http://forum.example.co.uk/*", "http://example.co.uk/*"],
    "https://www.example.com.cn/a": [
        "https://www.example.com.cn/*", "https://example.com.cn/*",
        "http://www.example.com.cn/*", "http://example.com.cn/*"],
    "https://www.baidu.cn/": [
        "https://www.baidu.cn/*", "https://baidu.cn/*", "http://www.baidu.cn/*", "http://baidu.cn/*"],
    "http://www.site.test:8080/gallery": [
        "https://www.site.test/*", "https://site.test/*",
        "http://www.site.test/*", "http://site.test/*"],
    "http://localhost:8080/": ["https://localhost/*", "http://localhost/*"],
    "http://127.0.0.1:8080/": ["https://127.0.0.1/*", "http://127.0.0.1/*"],
}


def _permission_origins(sites) -> dict:
    """What the extension asks for, computed by its own sites.js under node."""
    script = (EXTENSION / "sites.js").read_text(encoding="utf-8")
    run = subprocess.run(
        ["node", "-e", script + "\nconsole.log(JSON.stringify(Object.fromEntries(Object.entries(JSON.parse(process.argv[1]))"
         ".map(([site]) => [site, permissionOrigins(new URL(site))]))))", json.dumps(dict.fromkeys(sites))],
        capture_output=True, text=True, encoding="utf-8", check=True)
    return json.loads(run.stdout)


def test_bundled_extension_asks_only_for_what_a_sync_needs():
    manifest = json.loads((EXTENSION / "manifest.json").read_text(encoding="utf-8"))
    assert manifest["manifest_version"] == 3
    assert (EXTENSION / manifest["action"]["default_popup"]).is_file()
    assert (EXTENSION / manifest["background"]["service_worker"]).is_file()
    for script in (EXTENSION / "popup.html").read_text(encoding="utf-8").split('src="')[1:]:
        assert (EXTENSION / script.split('"')[0]).is_file()
    # Standing access to the collector only; each site is asked for on first use.
    assert manifest["host_permissions"] == ["http://127.0.0.1/*"]
    assert "cookies" in manifest["permissions"]
    assert manifest["optional_host_permissions"] == ["http://*/*", "https://*/*"]
    for path in manifest["icons"].values():
        assert (EXTENSION / path).is_file()


@pytest.mark.skipif(not shutil.which("node"), reason="node is needed to run the extension's own logic")
def test_extension_asks_for_the_addresses_login_cookies_live_on():
    """The browser checks permission against each cookie's own address and
    leaves out what it may not read: a site's login cookie sits on the
    registrable domain, a cookie without Secure sits at http:// even on an
    https site, and no cookie's address carries a port."""
    assert _permission_origins(SITES) == SITES


@pytest.mark.skipif(not shutil.which("node"), reason="node is needed to run the extension's own logic")
def test_extension_cookie_destination_is_always_literal_loopback():
    addresses = {
        "http://127.0.0.1:8765": "http://127.0.0.1:8765",
        "http://localhost:9000/": "http://127.0.0.1:9000",
        "https://127.0.0.1:8765": None,
        "http://example.invalid:8765": None,
        "http://127.0.0.1.example.invalid:8765": None,
        "http://127.0.0.1:8765@somewhere.invalid": None,
        "http://user@127.0.0.1:8765": None,
        "http://127.0.0.1:8765/path": None,
        "http://127.0.0.1:8765/?query=1": None,
    }
    script = (EXTENSION / "sites.js").read_text(encoding="utf-8")
    result = subprocess.run(
        ["node", "-e", script + "\nconsole.log(JSON.stringify(Object.fromEntries(Object.keys(JSON.parse(process.argv[1]))"
         ".map(value => [value, collectorUrl(value)?.origin || null]))))", json.dumps(addresses)],
        capture_output=True, text=True, encoding="utf-8", check=True)
    assert json.loads(result.stdout) == addresses


@pytest.mark.skipif(not shutil.which("node"), reason="node is needed to run the extension's own logic")
def test_every_permission_asked_for_is_one_the_manifest_declared():
    """The browser grants only what the manifest announced the extension may
    ask for, and refuses the whole request otherwise. It does not count a
    "*://" pattern as covered by the manifest's http:// and https:// lines, so
    the schemes have to be spelled out."""
    declared = json.loads((EXTENSION / "manifest.json").read_text(encoding="utf-8"))["optional_host_permissions"]
    for site, origins in _permission_origins(SITES).items():
        for origin in origins:
            assert origin.startswith(("https://", "http://")), (site, origin)
            assert f"{origin.split('://')[0]}://*/*" in declared or "*://*/*" in declared, (site, origin)


@pytest.mark.skipif(not os.getenv("SOCIAL_IMAGE_EXTENSION_E2E"),
                    reason="launches a real Edge; set SOCIAL_IMAGE_EXTENSION_E2E=1")
def test_edge_itself_accepts_every_permission_the_extension_asks_for(tmp_path):
    """Asks the real browser, without a click: a request the manifest does
    not cover is refused on the spot, a covered one waits for the user."""
    playwright = pytest.importorskip("playwright.async_api")
    extension = tmp_path / "扩展副本"
    shutil.copytree(EXTENSION, extension)
    for name in ("popup.js", "service_worker.js"):
        # Port 8765 may be the user's own running app: a test never reaches it.
        script = extension / name
        script.write_text(script.read_text(encoding="utf-8").replace(
            "http://127.0.0.1:8765", "http://127.0.0.1:9"), encoding="utf-8")
    origins = sorted({origin for site in _permission_origins(SITES).values() for origin in site})

    async def run():
        async with playwright.async_playwright() as driver:
            try:
                context = await driver.chromium.launch_persistent_context(
                    str(tmp_path / "profile"), channel="msedge", headless=True,
                    args=[f"--disable-extensions-except={extension}", f"--load-extension={extension}",
                          "--disable-features=DisableLoadExtensionCommandLineSwitch", "--no-proxy-server"])
            except playwright.Error as error:
                pytest.skip(f"Edge could not be launched here: {str(error)[:120]}")
            try:
                # Edge runs its own component extensions first: tell ours by name.
                worker = None
                for _ in range(40):
                    for candidate in context.service_workers:
                        try:
                            if await candidate.evaluate("() => chrome.runtime.getManifest().name") == "采集器登录同步":
                                worker = candidate
                        except Exception:
                            pass
                    if worker:
                        break
                    await asyncio.sleep(0.5)
                assert worker, "the extension did not load"
                # A plain resource page: the extension's APIs, and no script of its own.
                page = await context.new_page()
                await page.goto(f"chrome-extension://{worker.url.split('/')[2]}/popup.css")
                outcome = await asyncio.wait_for(page.evaluate("""async (origins) => Promise.race([
                    chrome.permissions.request({origins}).then(
                        granted => "granted=" + granted, error => "error: " + error.message),
                    new Promise(resolve => setTimeout(() => resolve("waiting for the user"), 4000))])""", origins),
                    timeout=20)
                assert "Only permissions specified in the manifest" not in outcome, outcome
                assert outcome == "waiting for the user", outcome
            finally:
                await context.close()

    asyncio.run(run())
