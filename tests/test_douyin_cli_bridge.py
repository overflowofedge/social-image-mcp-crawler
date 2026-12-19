import importlib.util
import json
from pathlib import Path


_SPEC = importlib.util.spec_from_file_location(
    "douyin_cli_bridge",
    Path(__file__).resolve().parents[1] / "scripts" / "douyin_cli_bridge.py",
)
assert _SPEC and _SPEC.loader
_MODULE = importlib.util.module_from_spec(_SPEC)
_SPEC.loader.exec_module(_MODULE)
_records = _MODULE._records
_configure_stdio = _MODULE._configure_stdio
_raise_for_empty_search = _MODULE._raise_for_empty_search
_search_galleries = _MODULE._search_galleries
_exact_record = _MODULE._exact_record
_load_cached_items = _MODULE._load_cached_items
_save_cached_items = _MODULE._save_cached_items
_cache_path = _MODULE._cache_path
_browser_endpoint = _MODULE._browser_endpoint
_browser_profile = _MODULE._browser_profile
_browser_user_matches = _MODULE._browser_user_matches
_browser_post_cursor = _MODULE._browser_post_cursor
_browser_items_from_payload = _MODULE._browser_items_from_payload
_looks_like_douyin_creator_url = _MODULE._looks_like_douyin_creator_url
_creator_items_from_profile_share = _MODULE._creator_items_from_profile_share
_fetch_creator_via_browser = _MODULE._fetch_creator_via_browser


def test_dy_cli_search_records_extract_aweme_info():
    payload = {"data": [{"aweme_info": {"aweme_id": "123", "images": []}}, {"other": True}]}
    assert _records(payload) == [{"aweme_id": "123", "images": []}]


def test_dy_cli_bridge_configures_utf8_stdio():
    _configure_stdio()


def test_dy_cli_verify_check_is_reported_as_an_error():
    import pytest

    with pytest.raises(RuntimeError, match="verify_check"):
        _raise_for_empty_search({"search_nil_info": {"search_nil_type": "verify_check"}})


def test_video_search_uses_dedicated_channel_after_empty_general_results():
    calls = []

    class Client:
        def search(self, query, *, search_type, count, offset=0):
            calls.append((query, search_type, count, offset))
            if search_type == "general":
                return {"data": []}
            return {"data": [{"aweme_info": {
                "aweme_id": "clip-1",
                "video": {"play_addr": {"url_list": ["https://video.test/clip.mp4"]}},
            }}]}

    _, galleries = _search_galleries(Client(), "Vinan", "videos", 8)

    assert [call[1] for call in calls] == ["general", "video"]
    assert galleries[0][0]["media_type"] == "video"


def test_search_fallback_preserves_verify_check_diagnostic():
    class Client:
        def search(self, query, *, search_type, count, offset=0):
            if search_type == "atlas":
                return {"data": [], "search_nil_info": {"search_nil_type": "verify_check"}}
            return {"data": []}

    import pytest

    with pytest.raises(RuntimeError, match="verify_check"):
        _search_galleries(Client(), "受限关键词", "images", 5)


def test_empty_video_search_is_a_normal_exhausted_result():
    calls = []

    class Client:
        def search(self, query, *, search_type, count, offset=0):
            calls.append((search_type, offset, count))
            return {"data": []}

    _, galleries = _search_galleries(Client(), "没有视频的关键词", "videos", 6, max_posts=30)

    assert galleries == []
    assert calls == [("general", 0, 10), ("video", 0, 10)]


def test_video_search_pages_one_session_until_target_or_post_budget(monkeypatch):
    calls = []
    monkeypatch.setenv("DOUYIN_SEARCH_SLEEP_SECONDS", "0.001")

    class Client:
        def search(self, query, *, search_type, count, offset=0):
            calls.append((search_type, offset, count))
            if search_type != "general":
                return {"data": []}
            return {"data": [{"aweme_info": {
                "aweme_id": f"clip-{offset}",
                "video": {"play_addr": {"url_list": [f"https://video.test/{offset}.mp4"]}},
            }}]}

    _, galleries = _search_galleries(Client(), "咖啡", "videos", 3, max_posts=25)

    assert [gallery[0]["post_id"] for gallery in galleries] == ["clip-0", "clip-10", "clip-20"]
    assert [call[1] for call in calls] == [0, 10, 20]


def test_missing_browser_dependency_explains_how_to_repair(monkeypatch):
    import asyncio
    import builtins
    import pytest
    from social_image_mcp.models import CreatorFetchRequest

    original_import = builtins.__import__

    def import_without_playwright(name, *args, **kwargs):
        if name == "playwright.async_api":
            raise ModuleNotFoundError("No module named 'playwright'", name="playwright")
        return original_import(name, *args, **kwargs)

    monkeypatch.setattr(builtins, "__import__", import_without_playwright)
    request = CreatorFetchRequest(platform="douyin", creator_id="sec-1", download=False)
    with pytest.raises(RuntimeError, match="Playwright 未安装.*安装桌面版.bat"):
        asyncio.run(_fetch_creator_via_browser(request))


def test_dy_cli_id_fallback_requires_exact_aweme_id():
    records = [{"aweme_id": "123"}, {"aweme_id": "1234"}]
    assert _exact_record(records, "123") == records[0]
    assert _exact_record(records, "999") is None


def test_dy_cli_cache_reuses_only_recent_exact_ids(tmp_path, monkeypatch):
    monkeypatch.setenv("DY_CLI_RESULT_CACHE", str(tmp_path / "results.json"))
    items = [{"id": "123:1", "post_id": "123", "image_url": "https://img.test/a.jpg"}]
    _save_cached_items(items)
    assert _load_cached_items("123") == items
    assert _load_cached_items("1234") == []


def test_image_only_cache_cannot_satisfy_a_video_request(tmp_path, monkeypatch):
    monkeypatch.setenv("DY_CLI_RESULT_CACHE", str(tmp_path / "results.json"))
    items = [{"id": "123", "image_url": "https://img.test/a.jpg"}]
    _save_cached_items(items)
    assert _load_cached_items("123", media_type="all") == []
    assert _load_cached_items("123", media_type="videos") == []


def test_profile_share_preserves_requested_media_and_later_videos(monkeypatch):
    from social_image_mcp.models import SearchRequest

    class Client:
        def resolve_creator_share_url(self, url):
            return "https://www.douyin.com/user/sec-1"

    items = [{"id": str(i), "media_type": "image"} for i in range(8)]
    items.append({"id": "clip", "media_type": "video"})

    def fetch(client, request, account=None):
        assert request.media_type == "all"
        assert request.max_posts == 17
        assert request.max_images == 2
        assert request.max_videos == 1
        assert request.per_post_limit == 1
        return {"items": items}

    monkeypatch.setattr(_MODULE, "_fetch_creator_with_fallback", fetch)
    request = SearchRequest(query="https://v.douyin.com/home/", media_type="all", image_limit=2,
                            video_limit=1, per_post_limit=1, max_posts=17)
    assert _creator_items_from_profile_share(Client(), request.query, 3, search_request=request) == items


def test_profile_share_image_mode_requests_video_covers(monkeypatch):
    from social_image_mcp.models import SearchRequest

    class Client:
        def resolve_creator_share_url(self, url):
            return "https://www.douyin.com/user/sec-1"

    def fetch(client, request, account=None):
        assert request.media_type == "images"
        assert request.include_video_covers is True
        return {"items": []}

    monkeypatch.setattr(_MODULE, "_fetch_creator_with_fallback", fetch)
    request = SearchRequest(
        query="https://v.douyin.com/-profile/", media_type="images",
        image_limit=3, max_posts=10,
    )
    assert _creator_items_from_profile_share(Client(), request.query, 3, search_request=request) == []


def test_dy_cli_relative_cache_is_anchored_to_project(monkeypatch):
    monkeypatch.setenv("DY_CLI_RESULT_CACHE", ".cache/custom-results.json")
    assert _cache_path() == Path(__file__).resolve().parents[1] / ".cache" / "custom-results.json"


def test_douyin_creator_url_detection_distinguishes_profile_paths():
    assert _looks_like_douyin_creator_url("https://www.douyin.com/user/sec-1")
    assert _looks_like_douyin_creator_url("https://v.douyin.com/abc/") is False
    assert _looks_like_douyin_creator_url("https://www.douyin.com/video/123") is False


def test_hyphenated_douyin_short_link_resolves_as_creator_profile(monkeypatch):
    import sys

    vendor = Path(__file__).resolve().parents[1] / "third_party" / "dy-cli" / "src"
    monkeypatch.syspath_prepend(str(vendor))
    from dy_cli.engines.api_client import DouyinAPIClient, SHORT_URL_PATTERN

    url = "https://v.douyin.com/-cHq0KkO5uE/"
    assert SHORT_URL_PATTERN.fullmatch(url)
    client = object.__new__(DouyinAPIClient)
    monkeypatch.setattr(
        client,
        "_short_url_redirects",
        lambda value: (["https://www.iesdouyin.com/share/user/MS4w-test"], "", ""),
    )
    assert client.resolve_creator_share_url(url) == "https://www.douyin.com/user/MS4w-test"


def test_douyin_profile_share_is_resolved_before_creator_collection(monkeypatch):
    class FakeClient:
        def resolve_creator_share_url(self, url):
            assert url == "https://v.douyin.com/home/"
            return "https://www.douyin.com/user/sec-1"

    candidate = {"id": "post:1", "image_url": "https://img.test/1.jpg"}
    monkeypatch.setattr(_MODULE, "_fetch_creator_with_fallback", lambda client, request, account=None: {"items": [candidate]})
    assert _creator_items_from_profile_share(FakeClient(), "https://v.douyin.com/home/", 3) == [candidate]


def test_douyin_creator_route_names_the_folder_account_to_the_identity_lookup(monkeypatch):
    from social_image_mcp.models import CreatorFetchRequest, CreatorIdentity, Platform

    seen = {}

    def fake_identity(client, requested, nickname=False, known_sec_uid=None):
        seen.update(requested=requested, nickname=nickname, known_sec_uid=known_sec_uid)
        return CreatorIdentity(platform=Platform.DOUYIN, requested_id=requested, canonical_id="sec-known",
                               source="test", matched_by="known_account")

    class Client:
        def get_user_posts(self, sec_uid, max_cursor, count):
            return {"aweme_list": [], "max_cursor": 0, "has_more": 0}

    monkeypatch.setattr(_MODULE, "douyin_identity", fake_identity)
    request = CreatorFetchRequest(platform="douyin", creator_name="放学小野猪", known_creator_id="sec-known",
                                  max_posts=1, max_images=1, download=False)
    result = _MODULE._fetch_creator(Client(), request)
    assert seen == {"requested": "放学小野猪", "nickname": True, "known_sec_uid": "sec-known"}
    assert result["identity"]["canonical_id"] == "sec-known"


def test_browser_fallback_opens_the_settled_account_instead_of_repeating_the_nickname_search(monkeypatch):
    """The native timeline is the endpoint Douyin blocks with 403; once the
    account is known, the browser only needs the profile page, not the
    user-search page that headless mode cannot pass."""
    import asyncio

    from social_image_mcp.models import CreatorFetchRequest, CreatorIdentity, Platform

    def fake_identity(client, requested, nickname=False, known_sec_uid=None):
        return CreatorIdentity(platform=Platform.DOUYIN, requested_id=requested, canonical_id="sec-known",
                               profile_url="https://www.douyin.com/user/sec-known",
                               source="test", matched_by="known_account")

    class Client:
        def get_user_posts(self, sec_uid, max_cursor, count):
            raise RuntimeError("HTTP 403: https://www.douyin.com/aweme/v1/web/aweme/post/")

    seen = {}

    async def fake_browser(request, account=None):
        seen.update(request.model_dump())
        return {"items": [{"id": "post:1"}], "warnings": []}

    # _sync_fetch installs the loop the fallback runs on; the test has none.
    loop = asyncio.new_event_loop()
    monkeypatch.setattr(asyncio, "get_event_loop", lambda: loop)
    monkeypatch.setenv("DOUYIN_BROWSER_FALLBACK", "auto")
    monkeypatch.setattr(_MODULE, "douyin_identity", fake_identity)
    monkeypatch.setattr(_MODULE, "_fetch_creator_via_browser", fake_browser)
    request = CreatorFetchRequest(platform="douyin", creator_name="放学小野猪", known_creator_id="sec-known",
                                  max_posts=1, max_images=1, download=False)
    try:
        result = _MODULE._fetch_creator_with_fallback(Client(), request)
    finally:
        loop.close()
    assert result["items"] == [{"id": "post:1"}]
    assert seen["profile_url"] == "https://www.douyin.com/user/sec-known"
    assert seen["creator_name"] is None and seen["creator_id"] is None


def test_browser_fallback_keeps_the_nickname_request_when_no_account_was_settled(monkeypatch):
    import asyncio

    from social_image_mcp.models import CreatorFetchRequest

    def unresolved(client, requested, nickname=False, known_sec_uid=None):
        raise ValueError("creator_identity_unresolved: exact nickname matched 0 users")

    seen = {}

    async def fake_browser(request, account=None):
        seen.update(request.model_dump())
        return {"items": []}

    loop = asyncio.new_event_loop()
    monkeypatch.setattr(asyncio, "get_event_loop", lambda: loop)
    monkeypatch.setenv("DOUYIN_BROWSER_FALLBACK", "auto")
    monkeypatch.setattr(_MODULE, "douyin_identity", unresolved)
    monkeypatch.setattr(_MODULE, "_fetch_creator_via_browser", fake_browser)
    request = CreatorFetchRequest(platform="douyin", creator_name="放学小野猪", max_posts=1, max_images=1, download=False)
    try:
        _MODULE._fetch_creator_with_fallback(object(), request)
    finally:
        loop.close()
    assert seen["creator_name"] == "放学小野猪"
    assert seen["profile_url"] is None


def test_browser_launch_falls_back_to_an_installed_channel():
    """MCP and CLI launches get no channel from start_app.ps1, and a fresh
    install has no bundled Chromium: use the system Edge/Chrome then."""
    import asyncio
    from types import SimpleNamespace

    attempts = []

    class Chromium:
        async def launch(self, **options):
            attempts.append(options)
            if "channel" not in options:
                raise RuntimeError("BrowserType.launch: Executable doesn't exist at C:\\cache\\chromium_headless_shell-1243\\chrome-headless-shell.exe")
            return "browser"

    playwright = SimpleNamespace(chromium=Chromium())
    assert asyncio.run(_MODULE._launch_browser(playwright, {"headless": True})) == "browser"
    assert attempts == [{"headless": True}, {"headless": True, "channel": "msedge"}]

    attempts.clear()
    assert asyncio.run(_MODULE._launch_browser(playwright, {"headless": True, "channel": "chrome"})) == "browser"
    assert attempts == [{"headless": True, "channel": "chrome"}]


def test_browser_launch_reports_other_failures_without_trying_another_browser():
    import asyncio
    from types import SimpleNamespace

    import pytest

    class Chromium:
        async def launch(self, **options):
            raise RuntimeError("BrowserType.launch: Target page, context or browser has been closed")

    with pytest.raises(RuntimeError, match="Target page"):
        asyncio.run(_MODULE._launch_browser(SimpleNamespace(chromium=Chromium()), {"headless": True}))


def test_browser_response_helpers_extract_profile_and_endpoint():
    profile = {"user": {"sec_uid": "sec-1", "nickname": "放学小野猪", "unique_id": "Gracebb0722"}}
    assert _browser_endpoint("https://www.douyin.com/aweme/v1/web/user/profile/other/?sec_user_id=sec-1") == "profile"
    assert _browser_profile(profile) == profile["user"]
    assert _browser_profile({"data": [{"user_info": profile["user"]}]}) == profile["user"]


def test_douyin_cli_uses_new_desktop_cookie_for_api_and_browser(monkeypatch, tmp_path):
    from types import SimpleNamespace
    from dy_cli.engines.api_client import DouyinAPIClient
    from dy_cli.utils import signature
    from social_image_mcp.accounts import save_session

    target = tmp_path / "login.json"
    monkeypatch.setenv("DOUYIN_BROWSER_STORAGE_STATE", str(target))
    save_session("douyin", {"cookies": [{"name": "sessionid", "value": "new-login", "domain": ".douyin.com", "path": "/", "expires": -1}]}, tmp_path)
    client = SimpleNamespace(cookie="old-login", close=lambda: None)
    monkeypatch.setattr(DouyinAPIClient, "from_config", lambda account: client)
    monkeypatch.setattr(_MODULE, "_configure_browser_runtime", lambda: None)

    async def close_sign_page():
        pass

    monkeypatch.setattr(signature, "close_sign_page", close_sign_page)
    monkeypatch.setenv("SOCIAL_IMAGE_CREATOR_REQUEST", '{"platform":"douyin","creator_id":"sec-test","download":false}')
    monkeypatch.setattr(_MODULE, "_fetch_creator_with_fallback", lambda actual, *_args: {"cookie": actual.cookie})
    assert _MODULE._browser_storage_state() == target
    result = _MODULE._sync_fetch(SimpleNamespace(account=None))
    assert result == {"cookie": "sessionid=new-login"}


def test_browser_user_search_requires_exact_account_id_and_dedupes_sec_uid():
    payload = {
        "data": [
            {"user_info": {"sec_uid": "sec-1", "unique_id": "Gracebb0722"}},
            {"user_info": {"sec_uid": "sec-1", "unique_id": "Gracebb0722"}},
            {"user_info": {"sec_uid": "sec-2", "unique_id": "Gracebb07220"}},
        ]
    }
    assert _browser_user_matches(payload, "Gracebb0722") == [payload["data"][0]["user_info"]]


def test_browser_user_search_matches_exact_nickname():
    payload = {"data": [
        {"user_info": {"sec_uid": "sec-1", "nickname": "放学小野猪"}},
        {"user_info": {"sec_uid": "sec-2", "nickname": "放学小野猪2"}},
    ]}
    assert _browser_user_matches(payload, "放学小野猪", nickname=True) == [payload["data"][0]["user_info"]]


def test_browser_user_search_preserves_rank_for_duplicate_exact_nicknames():
    payload = {"data": [
        {"user_info": {"sec_uid": "sec-ranked", "nickname": "同名账号"}},
        {"user_info": {"sec_uid": "sec-later", "nickname": "同名账号"}},
    ]}
    assert [row["sec_uid"] for row in _browser_user_matches(payload, "同名账号", nickname=True)] == [
        "sec-ranked", "sec-later",
    ]


def test_browser_post_cursor_normalizes_string_booleans_and_query_cursor():
    url = "https://www.douyin.com/aweme/v1/web/aweme/post/?sec_user_id=sec-1&max_cursor=18"
    assert _browser_endpoint(url) == "posts"
    assert _browser_post_cursor(url, {"max_cursor": 36, "has_more": "0"}) == ("36", False, "18")
    assert _browser_post_cursor(url, {"maxCursor": "36", "hasMore": "true"}) == ("36", True, "18")


def test_browser_post_response_uses_collector_identity_filter():
    from social_image_mcp.models import CreatorFetchRequest, CreatorIdentity, Platform
    from social_image_mcp.creator_protocol import CreatorCollector

    identity = CreatorIdentity(
        platform=Platform.DOUYIN,
        requested_id="Gracebb0722",
        canonical_id="sec-1",
        name="放学小野猪",
        source="dy-cli-browser",
        matched_by="exact_account_id",
    )
    request = CreatorFetchRequest(platform=Platform.DOUYIN, creator_id="Gracebb0722", max_posts=3, max_images=10, download=False)
    collector = CreatorCollector(identity, request)
    payload = {
        "aweme_list": [
            {"aweme_id": "p1", "author": {"sec_uid": "sec-1"}, "images": [{"url_list": ["https://img.test/1.jpg"]}]},
            {"aweme_id": "foreign", "author": {"sec_uid": "sec-other"}, "images": [{"url_list": ["https://img.test/foreign.jpg"]}]},
        ],
        "max_cursor": 18,
        "has_more": "true",
    }
    response_url = "https://www.douyin.com/aweme/v1/web/aweme/post/?sec_user_id=sec-1&max_cursor=0"
    assert _browser_items_from_payload(payload, identity, request, collector, response_url) is True
    result = collector.result()
    assert result["post_ids"] == ["p1"]
    assert result["rejected_posts"] == 1
    assert result["next_cursor"] == '{"native":"18","offset":0}'


def test_browser_post_response_ignores_wrong_resume_cursor():
    from social_image_mcp.models import CreatorFetchRequest, CreatorIdentity, Platform
    from social_image_mcp.creator_protocol import CreatorCollector

    identity = CreatorIdentity(platform=Platform.DOUYIN, requested_id="sec-1", canonical_id="sec-1", source="test", matched_by="sec_uid")
    request = CreatorFetchRequest(platform=Platform.DOUYIN, creator_id="sec-1", cursor='{"native":"18","offset":0}', download=False)
    collector = CreatorCollector(identity, request)
    payload = {"aweme_list": [], "max_cursor": 36, "has_more": False}
    assert _browser_items_from_payload(payload, identity, request, collector, "https://www.douyin.com/aweme/v1/web/aweme/post/?max_cursor=0") is False
    assert collector.pages_fetched == 0


def test_large_creator_request_can_continue_beyond_ten_pages():
    from social_image_mcp.models import CreatorFetchRequest, CreatorIdentity, Platform
    from social_image_mcp.creator_protocol import CreatorCollector

    identity = CreatorIdentity(
        platform=Platform.DOUYIN, requested_id="sec-1", canonical_id="sec-1",
        source="test", matched_by="sec_uid",
    )
    request = CreatorFetchRequest(
        platform=Platform.DOUYIN, creator_id="sec-1", max_posts=500,
        max_images=1000, download=False,
    )
    collector = CreatorCollector(identity, request)

    for page in range(1, 12):
        should_continue = collector.consume(
            [{"aweme_id": f"post-{page}", "author": {"sec_uid": "sec-1"}}],
            page,
            True,
        )
        assert should_continue is True

    assert collector.pages_fetched == 11


def test_short_clean_native_run_still_keeps_results_without_recovery(monkeypatch):
    """With recovery disabled (official off, browser off), a clean but short
    native run is kept as-is: no crash, no phantom retry."""
    _search_with_recovery = _MODULE._search_with_recovery

    def native(client, query, media_type, limit, max_posts=None, attempts_out=None):
        return {"data": []}, [[{"post_id": "post-1"}]]

    def must_not_run(*args, **kwargs):
        raise AssertionError("disabled recovery paths must not run")

    monkeypatch.setattr(_MODULE, "_search_galleries", native)
    monkeypatch.setattr(_MODULE, "_official_cli_enabled", lambda: False)
    monkeypatch.setattr(_MODULE, "_browser_fallback_enabled", lambda: False)
    monkeypatch.setattr(_MODULE, "_search_via_browser", must_not_run)
    galleries = _search_with_recovery(object(), "关键词", "images", 30,
                                      max_posts=100, account=None, seconds_left=30)
    assert galleries == [[{"post_id": "post-1"}]]


def test_search_recovery_merges_browser_results_after_challenge(monkeypatch):
    _search_with_recovery = _MODULE._search_with_recovery

    def native(client, query, media_type, limit, max_posts=None, attempts_out=None):
        if attempts_out is not None:
            attempts_out.append({"search_nil_info": {"search_nil_type": "verify_check"}})
        return {"data": []}, [[{"post_id": "post-1"}]]

    async def browser(query, media_type, limit, post_budget, *, account=None, known_post_ids=frozenset(), deadline_seconds=25):
        assert "post-1" in known_post_ids
        assert deadline_seconds <= 26
        return [[{"post_id": "post-2"}], [{"post_id": "post-3"}]]

    monkeypatch.setattr(_MODULE, "_search_galleries", native)
    monkeypatch.setattr(_MODULE, "_official_cli_enabled", lambda: False)
    monkeypatch.setattr(_MODULE, "_search_via_browser", browser)
    monkeypatch.setattr(_MODULE, "_browser_fallback_enabled", lambda: True)
    galleries = _search_with_recovery(object(), "关键词", "images", 30,
                                      max_posts=100, account=None, seconds_left=30)
    assert [[item["post_id"] for item in gallery] for gallery in galleries] == [
        ["post-1"], ["post-2"], ["post-3"],
    ]


def test_search_recovery_raises_when_browser_recovery_also_fails(monkeypatch):
    import pytest
    _search_with_recovery = _MODULE._search_with_recovery

    def native(client, query, media_type, limit, max_posts=None, attempts_out=None):
        raise RuntimeError("verify_check")

    def browser(*args, **kwargs):
        raise RuntimeError("browser blocked too")

    monkeypatch.setattr(_MODULE, "_search_galleries", native)
    monkeypatch.setattr(_MODULE, "_official_cli_enabled", lambda: False)
    monkeypatch.setattr(_MODULE, "_search_via_browser", browser)
    monkeypatch.setattr(_MODULE, "_browser_fallback_enabled", lambda: True)
    with pytest.raises(RuntimeError, match="浏览器恢复失败"):
        _search_with_recovery(object(), "关键词", "images", 30,
                              max_posts=100, account=None, seconds_left=30)


def test_search_recovery_keeps_native_results_when_recovery_fails_late(monkeypatch):
    _search_with_recovery = _MODULE._search_with_recovery

    def native(client, query, media_type, limit, max_posts=None, attempts_out=None):
        if attempts_out is not None:
            attempts_out.append({"search_nil_info": {"search_nil_type": "verify_check"}})
        return {"data": []}, [[{"post_id": "post-1"}]]

    def browser(*args, **kwargs):
        raise RuntimeError("browser blocked too")

    monkeypatch.setattr(_MODULE, "_search_galleries", native)
    monkeypatch.setattr(_MODULE, "_official_cli_enabled", lambda: False)
    monkeypatch.setattr(_MODULE, "_search_via_browser", browser)
    monkeypatch.setattr(_MODULE, "_browser_fallback_enabled", lambda: True)
    galleries = _search_with_recovery(object(), "关键词", "images", 30,
                                      max_posts=100, account=None, seconds_left=30)
    assert galleries == [[{"post_id": "post-1"}]]


_OFFICIAL_PAYLOAD = {
    "ok": True,
    "data": {
        "err_no": 0, "log_id": "L1",
        "data": {
            "cursor": 25, "has_more": True, "search_id": "S9",
            "result": [
                {"type": 1, "aweme_info": {"aweme_id": "111", "desc": "first"}},
                {"type": 1, "aweme_info": {"aweme_id": "222", "desc": "second"}},
                {"type": 2, "item_id": "333"},
                {"type": 1, "aweme_info": {"aweme_id": "222", "desc": "duplicate"}},
                "not-a-dict",
            ],
        },
    },
}


def test_official_search_rows_parses_order_and_skips_known(monkeypatch):
    import subprocess as subprocess_module
    _official_search_rows = _MODULE._official_search_rows

    calls = []

    def fake_run(arguments, **kwargs):
        calls.append(list(arguments))
        class Completed:
            stdout = json.dumps(_OFFICIAL_PAYLOAD)
            returncode = 0
        return Completed()

    monkeypatch.setattr(_MODULE.subprocess, "run", fake_run)
    monkeypatch.setattr(_MODULE, "_official_cli_path", lambda: "douyin-open-cli.exe")
    rows = _official_search_rows("关键词", "images", 10, known_ids={"999"}, budget_seconds=30)
    assert [row["id"] for row in rows] == ["111", "222", "333"]
    assert calls[0][0:6] == ["douyin-open-cli.exe", "search", "image-text", "--keyword", "关键词", "--count"]
    assert "--output" in calls[0]


def test_official_search_rows_paging_uses_cursor_and_search_id(monkeypatch):
    _official_search_rows = _MODULE._official_search_rows
    pages = [
        {"ok": True, "data": {"data": {"cursor": 25, "has_more": True, "search_id": "S1", "result": [
            {"type": 1, "aweme_info": {"aweme_id": "a1"}}]}}},
        {"ok": True, "data": {"data": {"cursor": 50, "has_more": False, "search_id": "S1", "result": [
            {"type": 1, "aweme_info": {"aweme_id": "a2"}}]}}},
    ]

    def fake_run(arguments, **kwargs):
        page = pages.pop(0)
        return type("C", (), {"stdout": json.dumps(page), "returncode": 0})()

    monkeypatch.setattr(_MODULE.subprocess, "run", fake_run)
    monkeypatch.setattr(_MODULE, "_official_cli_path", lambda: "douyin-open-cli.exe")
    rows = _official_search_rows("关键词", "videos", 10, known_ids=set(), budget_seconds=30)
    assert [row["id"] for row in rows] == ["a1", "a2"]


def test_official_search_disabled_by_env(monkeypatch):
    monkeypatch.setenv("DOUYIN_OFFICIAL_SEARCH", "off")
    monkeypatch.setattr(_MODULE, "_official_cli_path", lambda: "douyin-open-cli.exe")

    def explode(*args, **kwargs):
        raise AssertionError("official discovery must not run when disabled")

    monkeypatch.setattr(_MODULE.subprocess, "run", explode)
    monkeypatch.setattr(_MODULE, "_official_cli_path", lambda: "douyin-open-cli.exe")
    assert _MODULE._official_cli_enabled() is False
    assert _MODULE._official_search_rows("关键词", "images", 5, set(), 30) == []


def test_recovery_tries_official_discovery_before_browser(monkeypatch):
    _search_with_recovery = _MODULE._search_with_recovery
    order = []

    def native(client, query, media_type, limit, max_posts=None, attempts_out=None):
        attempts_out.append({"search_nil_info": {"search_nil_type": "verify_check"}})
        return {"data": []}, [[{"post_id": "p1", "image_url": "https://img.test/1.jpg"}]]

    async def browser(*args, **kwargs):
        order.append("browser")
        return []

    def official(client, cli, query, media_type, limit, known_ids, budget, sleep_seconds):
        order.append("official")
        return [[{"post_id": "p2", "image_url": "https://img.test/2.jpg"}]]

    monkeypatch.setattr(_MODULE, "_search_galleries", native)
    monkeypatch.setattr(_MODULE, "_official_search_galleries", official)
    monkeypatch.setattr(_MODULE, "_search_via_browser", browser)
    monkeypatch.setattr(_MODULE, "_official_cli_enabled", lambda: True)
    monkeypatch.setattr(_MODULE, "_browser_fallback_enabled", lambda: True)

    galleries = _search_with_recovery(object(), "关键词", "images", 30,
                                      max_posts=50, account=None, seconds_left=120)
    assert order == ["official", "browser"]
    assert [item["post_id"] for gallery in galleries for item in gallery] == ["p1", "p2"]


def test_recovery_skips_official_when_native_run_is_complete(monkeypatch):
    _search_with_recovery = _MODULE._search_with_recovery

    def native(client, query, media_type, limit, max_posts=None, attempts_out=None):
        return {"data": []}, [[{"post_id": f"p{n}"}] for n in range(30)]

    def explode(*args, **kwargs):
        raise AssertionError("complete native run needs no recovery")

    monkeypatch.setattr(_MODULE, "_search_galleries", native)
    monkeypatch.setattr(_MODULE, "_official_search_rows", explode)
    monkeypatch.setattr(_MODULE, "_official_search_galleries", explode)
    galleries = _search_with_recovery(object(), "关键词", "images", 30,
                                      max_posts=50, account=None, seconds_left=120)
    assert len(galleries) == 30


def test_recovery_official_shortfall_still_falls_to_browser(monkeypatch):
    _search_with_recovery = _MODULE._search_with_recovery
    order = []

    def native(client, query, media_type, limit, max_posts=None, attempts_out=None):
        attempts_out.append({"search_nil_info": {"search_nil_type": "verify_check"}})
        return {"data": []}, [[{"post_id": "p1"}]]

    def official(client, cli, query, media_type, limit, known_ids, budget, sleep_seconds):
        order.append("official")
        return []

    async def browser(*args, **kwargs):
        order.append("browser")
        return [[{"post_id": "p9"}]]

    monkeypatch.setattr(_MODULE, "_search_galleries", native)
    monkeypatch.setattr(_MODULE, "_official_search_galleries", official)
    monkeypatch.setattr(_MODULE, "_search_via_browser", browser)
    monkeypatch.setattr(_MODULE, "_official_cli_enabled", lambda: True)
    monkeypatch.setattr(_MODULE, "_browser_fallback_enabled", lambda: True)
    galleries = _search_with_recovery(object(), "关键词", "images", 30,
                                      max_posts=50, account=None, seconds_left=120)
    assert order == ["official", "browser"]
    assert [[item["post_id"] for item in gallery] for gallery in galleries] == [["p1"], ["p9"]]
