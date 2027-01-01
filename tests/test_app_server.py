import importlib.util
import asyncio
import json
from contextlib import contextmanager
from http.server import ThreadingHTTPServer
from pathlib import Path
import threading
import time
from urllib.request import Request, urlopen
from urllib.error import HTTPError
from urllib.parse import quote

import pytest


_SPEC = importlib.util.spec_from_file_location(
    "app_server",
    Path(__file__).resolve().parents[1] / "scripts" / "app_server.py",
)
assert _SPEC and _SPEC.loader
_MODULE = importlib.util.module_from_spec(_SPEC)
_SPEC.loader.exec_module(_MODULE)
_preview_referer = _MODULE._preview_referer
_creator_hint = _MODULE._creator_hint
_error_guidance = _MODULE._error_guidance
_task_report = _MODULE._task_report
_request_timeout = _MODULE._request_timeout


@contextmanager
def running_server(handler):
    with _MODULE.LocalHTTPServer(("127.0.0.1", 0), handler) as server:
        thread = threading.Thread(target=lambda: server.serve_forever(poll_interval=0.01), daemon=True)
        thread.start()
        try:
            yield server
        finally:
            server.shutdown()
            thread.join(timeout=2)


def test_desktop_port_cannot_be_shared_with_another_app_instance():
    with _MODULE.LocalHTTPServer(("127.0.0.1", 0), _MODULE.Handler) as server:
        with pytest.raises(OSError):
            with ThreadingHTTPServer(server.server_address, _MODULE.Handler):
                pass


@pytest.mark.parametrize("no_browser", [False, True])
def test_repeated_launch_reuses_running_desktop_without_starting_workers(monkeypatch, capsys, no_browser):
    opened = []
    monkeypatch.setattr(_MODULE.webbrowser, "open", opened.append)
    monkeypatch.setattr(_MODULE, "_Loop", lambda: pytest.fail("Duplicate launch started workers"))
    with running_server(_MODULE.Handler) as server:
        port = server.server_port
        arguments = ["app_server.py", "--port", str(port)]
        if no_browser:
            arguments.append("--no-browser")
        monkeypatch.setattr(_MODULE.sys, "argv", arguments)
        _MODULE.main()
        _MODULE.main()
        url = f"http://127.0.0.1:{port}/"
        assert opened == ([] if no_browser else [url, url])
        assert _MODULE._is_running_app(url)
    assert capsys.readouterr().out.count("应用已在运行") == 2


@pytest.mark.parametrize("identity", [
    {"app": "another-program", "root": str(_MODULE.ROOT)},
    {"app": _MODULE.APP_ID, "root": str(_MODULE.ROOT / "another-installation")},
])
def test_occupied_port_never_opens_another_program_or_installation(monkeypatch, identity):
    class OtherHandler(_MODULE.Handler):
        def do_GET(self):
            self._send(200, identity)

    monkeypatch.setattr(_MODULE.webbrowser, "open", lambda *_: pytest.fail("Opened another app"))
    monkeypatch.setattr(_MODULE, "_Loop", lambda: pytest.fail("Started workers on occupied port"))
    with running_server(OtherHandler) as server:
        monkeypatch.setattr(_MODULE.sys, "argv", ["app_server.py", "--port", str(server.server_port)])
        with pytest.raises(SystemExit, match="端口 .* 不可用"):
            _MODULE.main()


def test_preview_referer_uses_weibo_page_for_sina_image_hosts():
    assert _preview_referer("https://wx2.sinaimg.cn/mw2000/a.jpg") == "https://m.weibo.cn/"


def test_preview_referer_preserves_item_permalink():
    assert _preview_referer(
        "https://wx2.sinaimg.cn/mw2000/a.jpg",
        "https://m.weibo.cn/detail/123",
    ) == "https://m.weibo.cn/detail/123"


def test_desktop_form_treats_bilibili_nickname_as_creator_name():
    assert _creator_hint("机械人读书笔记", "bilibili", None) == ("机械人读书笔记", None)
    assert _creator_hint("Tech World", "bilibili", None) == ("Tech World", None)
    assert _creator_hint("288159073", "bilibili", None) == (None, "288159073")


def test_implicit_creator_failure_always_retries_as_keyword(monkeypatch):
    calls = []

    async def fake_search(query, **kwargs):
        calls.append((kwargs.get("creator_name"), kwargs.get("creator_id")))
        if kwargs.get("creator_name") or kwargs.get("creator_id"):
            return {"items": [], "error": {"code": "adapter_error", "message": "verify_check"}}
        return {"items": [{"id": "keyword-result", "media_type": "image"}]}

    class Runner:
        @staticmethod
        def call(awaitable, timeout=None):
            return asyncio.run(awaitable)

    activity = []
    monkeypatch.setattr(_MODULE, "search_images", fake_search)
    result = _MODULE._execute_search({
        "query": "Vinan", "platforms": ["douyin"], "max_results": 1,
        "media_type": "images", "image_limit": 1, "max_posts": 1,
        "download": False,
    }, Runner(), activity.append)

    assert calls == [(None, "Vinan"), (None, None)]
    assert result["items"][0]["id"] == "keyword-result"
    assert any("关键词检索" in event["message"] for event in activity)


def test_task_report_explains_when_image_settings_cannot_reach_target():
    report = _task_report(
        {
            "platforms": ["douyin"], "media_type": "images", "image_limit": 20,
            "per_post_limit": 3, "max_posts": 2, "download": False,
        },
        {"items": [{"id": str(index), "media_type": "image"} for index in range(6)]},
        1.25,
    )

    assert report["requested"]["images"] == 20
    assert report["found"]["images"] == 6
    assert report["shortfalls"]["images"] == 14
    assert any("理论最多只能取得 6 张图片" in issue["reason"] for issue in report["issues"])
    assert any("最多检索作品数" in issue["action"] for issue in report["issues"])


def test_bilibili_wbi_failure_has_plain_language_guidance():
    reason, action = _error_guidance("WBI API error -352", "bilibili")

    assert "安全验证" in reason
    assert "平台登录" in action and "直接重试" in action


def test_missing_query_guidance_tells_user_what_to_enter():
    reason, action = _error_guidance("请输入搜索提示词或链接", "douyin")

    assert reason == "没有填写要采集的账号或网址。"
    assert "账号昵称" in action
    assert "主页链接" in action


def test_douyin_short_link_parse_failure_is_not_reported_as_expired_login():
    reason, action = _error_guidance(
        "dy-cli 抖音请求失败: 无法从链接提取视频 ID: https://v.douyin.com/-cHq0KkO5uE/",
        "douyin",
    )

    assert "短链接" in reason
    assert "登录状态" not in reason
    assert "douyin.com/user" in action


def test_empty_custom_webpage_is_not_reported_as_expired_login():
    reason, action = _error_guidance(
        "没有找到可下载的正文图片或直接视频文件；已过滤图标、Logo 和小图。页面可能需要登录或动态加载。",
        "other",
    )

    assert reason == "自定义网页没有找到可下载的正文图片或直接视频。"
    assert "登录状态" not in reason
    assert "具体内容页面" in action


def test_custom_webpage_login_error_does_not_use_platform_login_logic():
    reason, action = _error_guidance("网页访问失败：HTTP 401 Unauthorized; login required", "other")

    assert reason == "自定义网页访问失败，页面可能需要权限或登录。"
    assert "平台登录卡片" in action
    assert "登录状态缺失" not in reason


def test_custom_webpage_http_error_does_not_fall_into_platform_security_guidance():
    reason, action = _error_guidance("网页访问失败：HTTP 403 Forbidden", "other")

    assert reason == "自定义网页访问失败，页面可能需要权限或登录。"
    assert "平台登录状态" not in action
    assert "平台登录卡片" in action


def test_task_report_separates_each_download_outcome():
    statuses = ["downloaded", "existing", "duplicate", "rejected", "failed"]
    result = {
        "items": [{"id": status, "media_type": "image"} for status in statuses],
        "downloads": [
            {
                "candidate_id": status, "media_type": "image", "status": status,
                **({"error": "network connection failed"} if status == "failed" else {}),
            }
            for status in statuses
        ],
    }
    report = _task_report(
        {"platforms": ["weibo"], "media_type": "images", "image_limit": 5, "download": True},
        result,
        0.5,
    )

    assert {name: report["downloads"][name]["images"] for name in statuses} == {
        name: 1 for name in statuses
    }
    assert report["successful"]["images"] == 2
    assert any("新下载 1 个，已存在 1 个，重复跳过 1 个" in log["message"] for log in report["logs"])
    assert any("网络连接失败" in issue["reason"] for issue in report["issues"])


def _image_record(candidate, url, status, sha256):
    return {"candidate_id": candidate, "media_type": "image", "status": status, "image_url": url, "sha256": sha256}


def test_task_report_explains_when_many_addresses_returned_one_identical_image():
    """A run saved one placeholder, skipped 81 more as "duplicates" and was
    shown as a clean success that owed its shortfall to the site login."""
    downloads = [
        _image_record(f"real-{n}", f"https://img.test/item/{n}/www.cos01.cc%20%2800{n}%29.jpg", "downloaded", f"sha-{n}")
        for n in range(3)
    ]
    lost = [
        _image_record(f"lost-{n}", f"https://img.test/item/1{n}/www.cos01.cc%20%2801{n}%29.jpg",
                      "downloaded" if n == 0 else "duplicate", "placeholder-sha")
        for n in range(6)
    ]
    report = _task_report(
        {"platforms": ["other"], "media_type": "images", "image_limit": 20, "download": True},
        {"items": [{"id": record["candidate_id"], "media_type": "image"} for record in downloads + lost],
         "downloads": downloads + lost},
        236.0,
    )

    saved = next(log for log in report["logs"] if log["message"].startswith("保存结果"))
    assert "失败 0 个" in saved["message"]
    # Literal counts stay as they are, but the run is no longer a clean success.
    assert saved["level"] == "warning"
    repeated = next(issue for issue in report["issues"] if "返回了同一张图" in issue["reason"])
    assert "有 6 个不同的图片地址" in repeated["reason"]
    assert "本次实际得到 4 张不同的图片" in repeated["action"]
    shortfall = next(issue for issue in report["issues"] if "实际可用数量比目标少" in issue["reason"])
    assert "返回了同一张图" in shortfall["action"]
    assert "登录当前站点" not in shortfall["action"]


def test_task_report_accepts_one_image_served_under_several_paths():
    downloads = [
        _image_record(f"real-{n}", f"https://site.test/{n}.jpg", "downloaded", f"sha-{n}") for n in range(3)
    ] + [
        # The same file (same name) mirrored under other paths is ordinary.
        _image_record(f"mirror-{n}", f"https://site.test/cdn/{n}/0.jpg", "duplicate", "sha-0")
        for n in range(4)
    ]
    report = _task_report(
        {"platforms": ["other"], "media_type": "images", "image_limit": 3, "download": True},
        {"items": [{"id": record["candidate_id"], "media_type": "image"} for record in downloads],
         "downloads": downloads},
        5.0,
    )

    assert not any("返回了同一张图" in issue["reason"] for issue in report["issues"])
    assert report["status"] == "success"


def test_task_report_does_not_flag_reposted_images_on_social_platforms():
    downloads = [
        _image_record(f"post-{n}", f"https://p3.douyinpic.com/~{n}.jpeg", "duplicate", "same-bytes")
        for n in range(5)
    ]
    report = _task_report(
        {"platforms": ["douyin"], "media_type": "images", "image_limit": 5, "download": True},
        {"items": [{"id": record["candidate_id"], "media_type": "image"} for record in downloads],
         "downloads": downloads},
        5.0,
    )

    assert not any("返回了同一张图" in issue["reason"] for issue in report["issues"])


def test_task_report_explains_incremental_run_with_no_new_files():
    report = _task_report(
        {
            "platforms": ["douyin"], "media_type": "videos", "video_limit": 3,
            "max_posts": 10, "download": True,
        },
        {"items": [], "downloads": [], "refresh_count": 2, "post_ids": ["old-post"]},
        0.2,
    )

    assert any("之前已经处理过" in issue["reason"] for issue in report["issues"])
    assert any("等待账号发布新作品" in issue["action"] for issue in report["issues"])


def test_task_report_uses_current_run_counts_and_explains_pagination_end():
    report = _task_report(
        {
            "platforms": ["douyin"], "media_type": "images", "image_limit": 5,
            "max_posts": 20, "download": False,
        },
        {
            "items": [], "posts_fetched": 90, "pages_fetched": 9,
            "current_posts_fetched": 12, "current_pages_fetched": 2,
            "current_pagination_stop_reason": "source_exhausted",
        },
        0.2,
    )

    assert any("本次检索：读取 2 页，检查 12 个作品" in log["message"] for log in report["logs"])
    assert any("平台未返回下一页游标" in log["message"] for log in report["logs"])


def test_large_task_report_explains_cli_rate_limit_risk():
    report = _task_report(
        {
            "platforms": ["bilibili"], "media_type": "videos", "video_limit": 500,
            "max_posts": 500, "download": False,
        },
        {"items": []},
        0.1,
    )

    warning = next(log for log in report["logs"] if "大批量任务" in log["message"])
    assert warning["level"] == "warning"
    assert "CLI 仍受平台访问频率" in warning["action"]


def test_large_video_job_gets_a_dynamic_desktop_timeout():
    timeout = _request_timeout({
        "media_type": "videos", "video_limit": 50, "max_posts": 50,
    })

    assert timeout > 300
    assert timeout <= 7200


def _read_task(server, task_id):
    with urlopen(f"http://127.0.0.1:{server.server_port}/api/tasks/{task_id}", timeout=3) as response:
        return json.loads(response.read())


def _wait_for_terminal_task(server, task_id):
    deadline = time.monotonic() + 3
    while time.monotonic() < deadline:
        task = _read_task(server, task_id)
        if task["state"] in {"completed", "failed"}:
            return task
        time.sleep(0.01)
    raise AssertionError("desktop task did not finish")


def test_search_http_returns_task_immediately_and_exposes_running_progress():
    class StubRunner:
        started = threading.Event()
        release = threading.Event()

        @classmethod
        def call(cls, awaitable, timeout=None):
            awaitable.close()
            cls.started.set()
            assert cls.release.wait(timeout=2)
            return {"items": [], "downloads": []}

    previous_runner = getattr(_MODULE.Handler, "runner", None)
    previous_tasks = _MODULE.Handler.tasks
    _MODULE.Handler.runner = StubRunner()
    _MODULE.Handler.tasks = _MODULE.TaskRegistry()
    try:
        with running_server(_MODULE.Handler) as server:
            request = Request(
                f"http://127.0.0.1:{server.server_port}/api/search",
                data=json.dumps({
                    "query": "测试账号", "platforms": ["douyin"],
                    "media_type": "images", "image_limit": 3,
                    "per_post_limit": 3, "max_posts": 1, "download": True,
                }).encode("utf-8"),
                headers={"Content-Type": "application/json; charset=utf-8",
                         "Origin": f"http://127.0.0.1:{server.server_port}",
                         "Sec-Fetch-Site": "same-origin"},
                method="POST",
            )
            with urlopen(request, timeout=3) as response:
                assert response.status == 202
                payload = json.loads(response.read())
            assert payload["task_id"]
            assert StubRunner.started.wait(timeout=1)
            running = _read_task(server, payload["task_id"])
            assert running["state"] == "running"
            assert running["stage"] == "preparing"
            StubRunner.release.set()
            task = _wait_for_terminal_task(server, payload["task_id"])
    finally:
        StubRunner.release.set()
        _MODULE.Handler.tasks = previous_tasks
        if previous_runner is None:
            delattr(_MODULE.Handler, "runner")
        else:
            _MODULE.Handler.runner = previous_runner

    assert task["state"] == "completed"
    assert task["result"]["task_report"]["status"] == "partial"
    assert task["result"]["task_report"]["requested"]["images"] == 3
    assert any("实际可用数量比目标少 3 张图片" in log["message"] for log in task["result"]["task_report"]["logs"])


@pytest.mark.parametrize(("headers", "expected"), [
    ({"Origin": "https://untrusted.test", "Content-Type": "text/plain"}, 403),
    ({"Origin": "https://untrusted.test", "Content-Type": "application/json"}, 403),
    ({"Origin": "null"}, 403),
    ({"Origin": "http://127.0.0.1:1"}, 403),
    ({"Host": "untrusted.test"}, 403),
    ({"Host": "127.0.0.1:1"}, 403),
    ({"Host": "untrusted.test", "Origin": "http://untrusted.test"}, 403),
    ({"Sec-Fetch-Site": "cross-site"}, 403),
    ({"Sec-Fetch-Site": "same-site"}, 403),
    ({"Origin": "chrome-extension://abcdefghijklmnopabcdefghijklmnop"}, 403),
    ({"Sec-Fetch-Site": "cross-site", "X-Collector-Extension": "1"}, 403),
    ({"Content-Type": "text/plain"}, 400),
    ({"Content-Type": "application/json-invalid"}, 400),
])
def test_untrusted_or_non_json_search_never_creates_task(monkeypatch, headers, expected):
    class NoTasks:
        def create(self):
            pytest.fail("Rejected HTTP request reached task creation")

    monkeypatch.setattr(_MODULE.Handler, "tasks", NoTasks())
    with running_server(_MODULE.Handler) as server:
        request = Request(f"http://127.0.0.1:{server.server_port}/api/search",
                          data=json.dumps({"query": "offline fixture"}).encode(),
                          headers={"Content-Type": "application/json", **headers}, method="POST")
        with pytest.raises(HTTPError) as error:
            urlopen(request, timeout=3)
        assert error.value.code == expected
        assert error.value.headers.get("Access-Control-Allow-Origin") is None


def test_api_gets_reject_cross_site_and_rebound_hosts(monkeypatch):
    class NoRunner:
        def call(self, awaitable, timeout=None):
            awaitable.close()
            pytest.fail("Rejected HTTP request reached preview fetch")

    monkeypatch.setattr(_MODULE.Handler, "runner", NoRunner(), raising=False)
    with running_server(_MODULE.Handler) as server:
        url = f"http://127.0.0.1:{server.server_port}"
        for path, headers in [
            ("/api/health", {"Host": f"untrusted.test:{server.server_port}"}),
            ("/api/health", {"Origin": "https://untrusted.test"}),
            ("/api/image?url=https%3A%2F%2Ffixture.invalid%2Fa.png", {"Sec-Fetch-Site": "cross-site"}),
            ("/api/extension", {"Origin": "https://untrusted.test", "X-Collector-Extension": "1"}),
        ]:
            with pytest.raises(HTTPError) as error:
                urlopen(Request(url + path, headers=headers), timeout=3)
            assert error.value.code == 403

        # Local clients can use localhost or 127.0.0.1 at the actual port.
        with urlopen(Request(url + "/api/health",
                             headers={"Host": f"localhost:{server.server_port}",
                                      "Origin": f"http://localhost:{server.server_port}"}), timeout=3) as response:
            assert response.status == 200
            assert response.headers["Cache-Control"] == "no-store"
            assert json.loads(response.read())["app"] == _MODULE.APP_ID


def test_oversized_post_and_active_task_capacity(monkeypatch):
    registry = _MODULE.TaskRegistry()
    active = [registry.create() for _ in range(_MODULE.MAX_ACTIVE_TASKS)]
    monkeypatch.setattr(_MODULE.Handler, "tasks", registry)
    with running_server(_MODULE.Handler) as server:
        url = f"http://127.0.0.1:{server.server_port}/api/search"
        for raw, expected in [
            (json.dumps({"query": "x" * _MODULE.MAX_REQUEST_BODY}).encode(), 413),
            (json.dumps({"query": "offline fixture"}).encode(), 429),
        ]:
            request = Request(url, data=raw, headers={"Content-Type": "application/json"}, method="POST")
            with pytest.raises(HTTPError) as error:
                urlopen(request, timeout=3)
            assert error.value.code == expected
    # Releasing a slot must allow the next local job.
    registry.finish(active[0]["task_id"], {})
    assert registry.create()["state"] == "queued"


def test_desktop_cannot_bind_public_interfaces(monkeypatch):
    monkeypatch.setattr(_MODULE.sys, "argv", ["app_server.py", "--host", "0.0.0.0"])
    monkeypatch.setattr(_MODULE, "_Loop", lambda: pytest.fail("Started public listener"))
    with pytest.raises(SystemExit) as error:
        _MODULE.main()
    assert error.value.code == 2


def test_search_task_failure_is_visible_through_progress_endpoint():
    class FailingRunner:
        @staticmethod
        def call(awaitable, timeout=None):
            awaitable.close()
            raise RuntimeError("source unavailable")

    previous_runner = getattr(_MODULE.Handler, "runner", None)
    previous_tasks = _MODULE.Handler.tasks
    _MODULE.Handler.runner = FailingRunner()
    _MODULE.Handler.tasks = _MODULE.TaskRegistry()
    try:
        with running_server(_MODULE.Handler) as server:
            request = Request(
                f"http://127.0.0.1:{server.server_port}/api/search",
                data=json.dumps({"query": "测试账号", "platforms": ["douyin"]}).encode("utf-8"),
                headers={"Content-Type": "application/json"}, method="POST",
            )
            with urlopen(request, timeout=3) as response:
                payload = json.loads(response.read())
            task = _wait_for_terminal_task(server, payload["task_id"])
    finally:
        _MODULE.Handler.tasks = previous_tasks
        if previous_runner is None:
            delattr(_MODULE.Handler, "runner")
        else:
            _MODULE.Handler.runner = previous_runner

    assert task["state"] == "failed"
    assert task["result"]["error"]["message"] == "source unavailable"
    assert task["activity"][-1]["level"] == "error"


@pytest.mark.parametrize("platform", ["douyin", "weibo", "xhs", "bilibili", "x", "instagram"])
def test_login_http_is_async_deduplicated_and_can_be_cancelled(monkeypatch, tmp_path, platform):
    from scripts.account_login import LoginManager
    monkeypatch.setenv(f"{platform.upper()}_BROWSER_STORAGE_STATE", str(tmp_path / "session.json"))
    monkeypatch.delenv(f"{platform.upper()}_GALLERY_DL_COOKIES_FILE", raising=False)
    waiting = threading.Event()

    async def login(platform, root, cancel, update):
        update("waiting", "等待手机确认")
        waiting.set()
        while not cancel.is_set():
            await asyncio.sleep(0.01)
        raise asyncio.CancelledError()

    manager = LoginManager(tmp_path, login)
    monkeypatch.setattr(_MODULE.Handler, "logins", manager)
    with running_server(_MODULE.Handler) as server:
        base = f"http://127.0.0.1:{server.server_port}"

        def post(path, data, origin=None):
            headers = {"Content-Type": "application/json"}
            if origin:
                headers["Origin"] = origin
            request = Request(base + path, data=json.dumps(data).encode(), headers=headers, method="POST")
            with urlopen(request, timeout=2) as response:
                return response.status, json.loads(response.read())

        status, first = post("/api/login", {"platform": platform}, base)
        assert status == 202 and waiting.wait(1)
        _, repeated = post("/api/login", {"platform": platform})
        assert first["task_id"] == repeated["task_id"]
        with urlopen(base + "/api/login") as response:
            platforms = json.loads(response.read())["platforms"]
        assert {row["platform"] for row in platforms} == {"douyin", "weibo", "xhs", "bilibili", "x", "instagram"}
        assert next(row for row in platforms if row["platform"] == platform)["state"] == "waiting"
        with pytest.raises(HTTPError) as error:
            post("/api/login", {"platform": platform}, "https://untrusted.test")
        assert error.value.code == 403
        with pytest.raises(HTTPError) as error:
            post("/api/login", {"platform": "unsupported"})
        assert error.value.code == 400
        post("/api/login/cancel", {"platform": platform})
    manager.close()
    assert manager.status(platform)["state"] == "cancelled"


def test_extension_delivers_the_site_session_while_the_browser_stays_open(monkeypatch, tmp_path):
    """With the browser open its cookie file stays locked; the bundled
    extension reads the site's cookies through the browser's own API and hands
    them to this endpoint. Pages on the web must not be able to."""
    from scripts import web_login
    monkeypatch.setattr(web_login, "sync_browser_cookies", lambda root, url: {
        "ok": False, "state": "failed", "message": "Edge 正在运行，它的 Cookie 数据库不允许其他程序读取。",
        "extension_needed": True, "domain": "www.site.test"})
    monkeypatch.setattr(_MODULE.Handler, "web_logins", _MODULE.WebLoginManager(tmp_path))
    url = "https://www.site.test/gallery"
    cookies = [{"name": "auth", "value": "secret", "domain": ".site.test", "path": "/",
                "secure": True, "httpOnly": True, "sameSite": "lax", "session": True}]
    extension_origin = "chrome-extension://" + "abcdefghijklmnopabcdefghijklmnop"
    with running_server(_MODULE.Handler) as server:
        base = f"http://127.0.0.1:{server.server_port}"

        def post(path, data, origin=None, content_type="application/json", extra_headers=None):
            headers = {"Content-Type": content_type, **(extra_headers or {})}
            if origin:
                headers["Origin"] = origin
            request = Request(base + path, data=json.dumps(data).encode(), headers=headers, method="POST")
            try:
                with urlopen(request, timeout=2) as response:
                    return response.status, json.loads(response.read())
            except HTTPError as error:
                return error.code, json.loads(error.read())

        def get(path, **headers):
            with urlopen(Request(base + path, headers=headers), timeout=2) as response:
                return json.loads(response.read())

        _, waiting = post("/api/web-login/sync", {"url": url}, base)
        assert waiting["extension_needed"] is True
        # The page asking for the folder is not the extension; the service
        # worker's request carries a header instead of an origin of its own.
        assert get("/api/extension")["seen"] is False
        assert get("/api/extension", **{"X-Collector-Extension": "1"})["seen"] is True
        # The extension asks what the page is waiting for.
        asked = get("/api/extension", Origin=extension_origin)
        assert asked["pending"]["url"] == url and asked["extension"] == str(_MODULE.ROOT / "extension")
        shown = get(f"/api/web-login?url={quote(url, safe='')}")
        assert shown["extension_seen_at"] is not None and shown["imported_at"] is None

        # A web page cannot hand cookies over, whatever origin it claims, and
        # a plain form post never carries JSON.
        assert post("/api/web-login/import", {"url": url, "cookies": cookies}, "https://untrusted.test")[0] == 403
        assert post("/api/web-login/import", {"url": url, "cookies": cookies}, extension_origin, "text/plain")[0] == 400
        assert post("/api/web-login/import", {"url": "not-a-url", "cookies": cookies}, extension_origin)[1]["state"] == "invalid"
        # Chromium extension requests may omit Origin but use the bundled marker.
        _, marker_import = post("/api/web-login/import", {"url": "not-a-url", "cookies": cookies},
                                extra_headers={"Sec-Fetch-Site": "cross-site", "X-Collector-Extension": "1"})
        assert marker_import["state"] == "invalid"
        assert post("/api/web-login/import", {"url": url, "cookies": cookies}, "https://untrusted.test",
                    extra_headers={"X-Collector-Extension": "1"})[0] == 403
        status, delivered = post("/api/web-login/import", {"url": url, "cookies": cookies}, extension_origin)
        assert status == 200 and delivered["state"] == "saved" and delivered["count"] == 1
        saved = json.loads((tmp_path / ".cache" / "web-sessions" / "www.site.test.json").read_text(encoding="utf-8"))
        assert saved["cookies"][0]["value"] == "secret" and saved["cookies"][0]["expires"] == -1
        # The page keeps polling the status while the user clicks the extension.
        shown = get(f"/api/web-login?url={quote(url, safe='')}")
        assert shown["imported_at"] is not None and shown["imported_count"] == 1 and shown["state"] == "saved"
        assert get("/api/extension", Origin=extension_origin)["pending"] is None
        assert get("/api/extension")["seen"] is True


def test_expand_post_budget_links_media_target_to_post_scope():
    expand = _MODULE._expand_post_budget
    body = {"media_type": "images", "image_limit": 200, "video_limit": 0,
            "per_post_limit": 3, "max_posts": 20}
    expanded = expand(body)
    # 200 images at 3 per post need 67 posts plus max(5, 67//4) headroom.
    assert expanded == 83
    assert body["max_posts"] == 83
    # A budget that already covers the target stays untouched.
    body = {"media_type": "images", "image_limit": 30, "video_limit": 0,
            "per_post_limit": 3, "max_posts": 50}
    assert expand(body) is None
    assert body["max_posts"] == 50
    # Videos ride one per post and need headroom for non-video posts.
    body = {"media_type": "videos", "image_limit": 0, "video_limit": 100,
            "per_post_limit": None, "max_posts": 20}
    assert expand(body) == 125
    # The hard ceiling of 500 posts is respected.
    body = {"media_type": "all", "image_limit": 1000, "video_limit": 1000,
            "per_post_limit": 1, "max_posts": 20}
    assert expand(body) == 500


def test_page_can_list_a_works_pictures_and_send_back_its_choice(monkeypatch):
    """"选择图片" reads every picture of a collected work and then sends back
    what to keep; both only from the page, with a request that makes sense."""
    calls = []

    class Picker:
        async def images(self, body):
            calls.append(("images", body))
            return {"ok": True, "items": [{"media_index": 1, "saved": None}]}

        async def select(self, body):
            calls.append(("select", body))
            if body.get("keep") == [99]:
                raise ValueError("选择里有不属于这个作品的图片，请重新打开后重试。")
            return {"ok": True, "removed": 0, "added": 1}

    class Runner:
        @staticmethod
        def call(awaitable, timeout=None):
            return asyncio.run(awaitable)

    monkeypatch.setattr(_MODULE.Handler, "picker", Picker())
    monkeypatch.setattr(_MODULE.Handler, "runner", Runner(), raising=False)
    work = {"post_id": "7716440149055407615", "folder": r"C:\downloads\douyin\公子姓張"}
    with running_server(_MODULE.Handler) as server:
        base = f"http://127.0.0.1:{server.server_port}"

        def post(path, data, origin=None):
            headers = {"Content-Type": "application/json"}
            if origin:
                headers["Origin"] = origin
            request = Request(base + path, data=json.dumps(data).encode(), headers=headers, method="POST")
            try:
                with urlopen(request, timeout=5) as response:
                    return response.status, json.loads(response.read())
            except HTTPError as error:
                return error.code, json.loads(error.read())

        status, listed = post("/api/work/images", work)
        assert status == 200 and listed["items"] == [{"media_index": 1, "saved": None}]
        status, chosen = post("/api/work/select", dict(work, keep=[1]))
        assert status == 200 and chosen["added"] == 1
        status, refused = post("/api/work/select", dict(work, keep=[99]))
        assert status == 400 and "不属于这个作品" in refused["error"]["message"]
        # Another page cannot use it, and the request has to be an object.
        assert post("/api/work/select", dict(work, keep=[1]), "https://untrusted.test")[0] == 403
        assert post("/api/work/select", [1, 2])[0] == 400
    assert [name for name, _ in calls] == ["images", "select", "select"]
    assert calls[1][1]["keep"] == [1]
