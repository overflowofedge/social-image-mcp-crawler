import json
import shutil
import subprocess
from pathlib import Path

import pytest

from scripts import web_login

EXTENSION = web_login.EXTENSION_DIR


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
    registrable domain, so asking for the host alone returns the rest."""
    script = (EXTENSION / "sites.js").read_text(encoding="utf-8")
    sites = {
        "https://www.lcoser02.cc/forum.php": ["*://www.lcoser02.cc/*", "*://lcoser02.cc/*"],
        "https://lcoser02.cc/": ["*://lcoser02.cc/*"],
        "https://forum.example.co.uk/thread": ["*://forum.example.co.uk/*", "*://example.co.uk/*"],
        "https://www.example.com.cn/a": ["*://www.example.com.cn/*", "*://example.com.cn/*"],
        "https://www.baidu.cn/": ["*://www.baidu.cn/*", "*://baidu.cn/*"],
        "http://www.site.test:8080/gallery": ["*://www.site.test/*", "*://site.test/*"],
        "http://localhost:8080/": ["*://localhost/*"],
        "http://127.0.0.1:8080/": ["*://127.0.0.1/*"],
    }
    run = subprocess.run(
        ["node", "-e", script + "\nconsole.log(JSON.stringify(Object.fromEntries(Object.entries(JSON.parse(process.argv[1]))"
         ".map(([site]) => [site, permissionOrigins(new URL(site))]))))", json.dumps(sites)],
        capture_output=True, text=True, encoding="utf-8", check=True)
    assert json.loads(run.stdout) == sites
