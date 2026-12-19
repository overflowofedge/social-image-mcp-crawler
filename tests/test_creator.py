import asyncio
import io
import json
import sqlite3
import time
from pathlib import Path
import httpx
import pytest
from PIL import Image

from social_image_mcp.creator_protocol import CreatorCollector, creator_target, douyin_identity, pack_cursor, unpack_cursor
from social_image_mcp.creator_service import CreatorImageService
from social_image_mcp.downloader import ImageDownloader
from social_image_mcp.models import CreatorFetchRequest, CreatorIdentity, DownloadRecord, ImageCandidate, Platform
from social_image_mcp.progress import progress_context
from social_image_mcp.sources import CreatorSourceResult
from social_image_mcp.weibo import WeiboApi, WeiboError


def _identity() -> CreatorIdentity:
    return CreatorIdentity(platform=Platform.DOUYIN, requested_id="Gracebb0722", canonical_id="sec-1", name="放学小野猪", source="test", matched_by="exact_account_id")


def test_creator_target_requires_platform_specific_ids():
    assert creator_target("douyin", "douyin-user:Gracebb0722") == "Gracebb0722"
    assert creator_target("weibo", "https://weibo.com/u/5756404150") == "5756404150"
    with pytest.raises(ValueError):
        creator_target("weibo", "weibo-user:alice")


def test_creator_name_request_is_supported():
    request = CreatorFetchRequest(platform=Platform.DOUYIN, creator_name="放学小野猪", media_type="videos", download=False)
    assert request.creator_name == "放学小野猪"
    assert request.media_type == "videos"
    chinese_id = CreatorFetchRequest(platform=Platform.DOUYIN, creator_id="放学小野猪", download=False)
    assert chinese_id.creator_name == "放学小野猪" and chinese_id.creator_id is None


def test_different_creator_ids_run_concurrently(tmp_path):
    class Settings:
        cache_path = str(tmp_path / "cache.sqlite3")
        creator_timeout_seconds = 5

    async def run():
        service = CreatorImageService(Settings(), object(), object())

        async def fake_fetch(request):
            await asyncio.sleep(0.12)
            return {"items": [], "downloads": [], "error": None}

        service._fetch = fake_fetch
        requests = [
            CreatorFetchRequest(platform=Platform.WEIBO, creator_id="10001", download=False),
            CreatorFetchRequest(platform=Platform.WEIBO, creator_id="10002", download=False),
        ]
        started = time.perf_counter()
        await asyncio.gather(*(service.fetch(request) for request in requests))
        assert time.perf_counter() - started < 0.22

    asyncio.run(run())


def test_weibo_nickname_uses_authenticated_fallback_after_public_432(tmp_path):
    class Settings:
        cache_path = str(tmp_path / "cache.sqlite3")
        output_dir = str(tmp_path / "out")
        creator_timeout_seconds = 5
        def ensure_output_dir(self, value=None):
            path = __import__("pathlib").Path(value or self.output_dir)
            path.mkdir(parents=True, exist_ok=True)
            return path
    class Native:
        async def fetch_creator(self, request):
            raise WeiboError("weibo public API returned HTTP 432")
    class Sources:
        async def fetch_creator(self, request):
            assert request.creator_name == "凌云Tiger1"
            identity = CreatorIdentity(platform=Platform.WEIBO, requested_id=request.creator_name,
                                       canonical_id="5984743446", name=request.creator_name,
                                       profile_url="https://weibo.com/u/5984743446", source="media-crawler", matched_by="exact_account_name")
            item = ImageCandidate(id="post:1", platform=Platform.WEIBO,
                                  image_url="https://wx.test/photo.jpg", creator_id=identity.canonical_id,
                                  post_id="post", media_index=1)
            return CreatorSourceResult(identity=identity, items=[item], posts_fetched=1, post_ids=("post",), pages_fetched=1)
    async def run():
        service = CreatorImageService(Settings(), Sources(), object(), weibo=Native())
        return await service.fetch(CreatorFetchRequest(platform=Platform.WEIBO, creator_name="凌云Tiger1", download=False, resume=False))
    result = asyncio.run(run())
    assert result["error"] is None
    assert result["identity"]["canonical_id"] == "5984743446"
    assert result["items"][0]["post_id"] == "post"


def test_weibo_profile_to_image_and_video_files(tmp_path):
    image = io.BytesIO()
    Image.new("RGB", (40, 30), "blue").save(image, format="PNG")
    def handler(request):
        if request.url.host == "wx.test":
            return httpx.Response(200, headers={"content-type": "image/png"}, content=image.getvalue())
        if request.url.host == "video.test":
            return httpx.Response(200, headers={"content-type": "video/mp4"}, content=b"video-data")
        container = request.url.params.get("containerid")
        if container == "1005055984743446":
            return httpx.Response(200, json={"ok": 1, "data": {"userInfo": {"idstr": "5984743446", "screen_name": "凌云Tiger1"}}})
        if container == "1076035984743446":
            return httpx.Response(200, json={"ok": 1, "data": {"cards": [
                {"mblog": {"id": "image-post", "user": {"idstr": "5984743446"}, "pics": [{"large": {"url": "https://wx.test/image.png"}}]}},
                {"mblog": {"id": "video-post", "user": {"idstr": "5984743446"}, "page_info": {"media_info": {"mp4_hd_mp4": "https://video.test/video.mp4"}}}},
            ], "cardlistInfo": {"since_id": 0}}})
        return httpx.Response(404)
    class Settings:
        cache_path = str(tmp_path / "cache.sqlite3")
        output_dir = str(tmp_path / "out")
        creator_timeout_seconds = 5
        def ensure_output_dir(self, value=None):
            from pathlib import Path
            path = Path(value or self.output_dir)
            path.mkdir(parents=True, exist_ok=True)
            return path
    async def run():
        async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
            api = WeiboApi(client)
            class Sources:
                async def fetch_creator(self, request):
                    return await api.fetch_creator(request)
            service = CreatorImageService(Settings(), Sources(), ImageDownloader(client))
            request = CreatorFetchRequest(platform=Platform.WEIBO, profile_url="https://weibo.com/u/5984743446",
                                          media_type="all", max_images=2, max_videos=2, output_dir=str(tmp_path / "out"), resume=False)
            return await service.fetch(request)
    result = asyncio.run(run())
    assert result["error"] is None
    assert {record["media_type"] for record in result["downloads"]} == {"image", "video"}
    assert all(record["status"] == "downloaded" for record in result["downloads"])
    assert {__import__("pathlib").Path(record["path"]).suffix for record in result["downloads"]} == {".png", ".mp4"}


def test_douyin_identity_resolves_exact_nickname():
    class Client:
        def search_users(self, value, count=20):
            return {"user_list": [{"user_info": {"sec_uid": "sec-1", "nickname": value}}]}
        def get_user_profile(self, sec_uid):
            return {"sec_uid": sec_uid, "nickname": "放学小野猪"}
    identity = douyin_identity(Client(), "放学小野猪", nickname=True)
    assert identity.canonical_id == "sec-1"
    assert identity.matched_by == "exact_account_name"


def test_douyin_identity_uses_first_confirmed_ranked_exact_nickname():
    class Client:
        def search_users(self, value, count=20):
            return {"user_list": [
                {"user_info": {"sec_uid": "sec-ranked", "nickname": value}},
                {"user_info": {"sec_uid": "sec-later", "nickname": value}},
            ]}

        def get_user_profile(self, sec_uid):
            return {"sec_uid": sec_uid, "nickname": "同名账号"}

    identity = douyin_identity(Client(), "同名账号", nickname=True)
    assert identity.canonical_id == "sec-ranked"
    assert identity.matched_by == "ranked_exact_account_name"


def test_douyin_identity_prefers_the_account_already_downloaded_under_the_name():
    """Douyin's user search drops the exact match under risk control and
    several accounts can share a name; the account a folder already holds
    under the name settles the identity without any search."""
    calls = []

    class Client:
        def search_users(self, value, count=20, offset=0):
            calls.append(("search_users", offset))
            return {"user_list": [{"user_info": {"sec_uid": "sec-impostor", "nickname": value}}]}

        def get_user_profile(self, sec_uid):
            calls.append(("profile", sec_uid))
            return {"sec_uid": sec_uid, "nickname": "放学小野猪" if sec_uid == "sec-known" else "同名小号"}

    identity = douyin_identity(Client(), "放学小野猪", nickname=True, known_sec_uid="sec-known")
    assert identity.canonical_id == "sec-known"
    assert identity.matched_by == "known_account"
    assert calls == [("profile", "sec-known")]


def test_douyin_identity_searches_again_when_the_known_account_was_renamed():
    class Client:
        def search_users(self, value, count=20):
            return {"user_list": [{"user_info": {"sec_uid": "sec-1", "nickname": value}}]}

        def get_user_profile(self, sec_uid):
            return {"sec_uid": sec_uid, "nickname": "新名字" if sec_uid == "sec-old" else "放学小野猪"}

    identity = douyin_identity(Client(), "放学小野猪", nickname=True, known_sec_uid="sec-old")
    assert identity.canonical_id == "sec-1"
    assert identity.matched_by == "exact_account_name"


def test_douyin_identity_pages_the_user_search_until_the_exact_nickname_appears(monkeypatch):
    from social_image_mcp import creator_protocol

    monkeypatch.setattr(creator_protocol.time, "sleep", lambda seconds: None)
    pages = {
        0: {"has_more": True, "user_list": [{"user_info": {"sec_uid": "sec-fuzzy", "nickname": "韵韵"}}]},
        20: {"has_more": True, "user_list": [{"user_info": {"sec_uid": "sec-exact", "nickname": "韵韵早点睡"}}]},
    }
    offsets = []

    class Client:
        def search_users(self, value, count=20, offset=0):
            offsets.append(offset)
            return pages[offset]

        def get_user_profile(self, sec_uid):
            return {"sec_uid": sec_uid, "nickname": "韵韵早点睡"}

    identity = douyin_identity(Client(), "韵韵早点睡", nickname=True)
    assert identity.canonical_id == "sec-exact"
    assert offsets == [0, 20]


def test_douyin_identity_stops_paging_when_douyin_demands_a_verification(monkeypatch):
    from social_image_mcp import creator_protocol

    monkeypatch.setattr(creator_protocol.time, "sleep", lambda seconds: None)
    offsets = []

    class Client:
        def search_users(self, value, count=20, offset=0):
            offsets.append(offset)
            if offset == 0:
                return {"has_more": True, "user_list": [{"user_info": {"sec_uid": "sec-fuzzy", "nickname": "韵韵"}}]}
            return {"has_more": 0, "user_list": [], "search_nil_info": {"search_nil_type": "verify_check"}}

    with pytest.raises(ValueError, match="creator_identity_unresolved.*verify_check"):
        douyin_identity(Client(), "韵韵早点睡", nickname=True)
    assert offsets == [0, 20]


def test_douyin_identity_gives_up_after_a_bounded_number_of_user_search_pages(monkeypatch):
    from social_image_mcp import creator_protocol

    monkeypatch.setattr(creator_protocol.time, "sleep", lambda seconds: None)
    offsets = []

    class Client:
        def search_users(self, value, count=20, offset=0):
            offsets.append(offset)
            return {"has_more": True, "user_list": [{"user_info": {"sec_uid": f"sec-fuzzy-{offset}", "nickname": "韵韵"}}]}

    with pytest.raises(ValueError, match="creator_identity_unresolved"):
        douyin_identity(Client(), "韵韵早点睡", nickname=True)
    assert offsets == [0, 20, 40]


def test_creator_collector_hard_filters_author_and_keeps_media_order():
    identity = _identity()
    request = CreatorFetchRequest(platform=Platform.DOUYIN, creator_id="Gracebb0722", max_posts=2, max_images=10, download=False)
    collector = CreatorCollector(identity, request)
    rows = [
        {"aweme_id": "p1", "author": {"sec_uid": "sec-1"}, "desc": "one", "images": [{"url_list": ["https://img.test/1.jpg"]}, {"url_list": ["https://img.test/2.jpg"]}]},
        {"aweme_id": "foreign", "author": {"sec_uid": "other"}, "images": [{"url_list": ["https://img.test/foreign.jpg"]}]},
    ]
    assert collector.consume(rows, "1", True) is False
    result = collector.result()
    assert result["post_ids"] == ["p1"]
    assert [item["id"] for item in result["items"]] == ["p1:1", "p1:2"]
    assert result["rejected_posts"] == 1


def test_creator_cursor_round_trip():
    cursor = pack_cursor(18, 2)
    assert unpack_cursor(cursor) == ("18", 2)
    with pytest.raises(ValueError):
        unpack_cursor("bad")


def test_creator_service_does_not_call_semantic_or_vision(tmp_path):
    class Settings:
        cache_path = str(tmp_path / "cache.sqlite3")
        output_dir = str(tmp_path / "out")
        creator_timeout_seconds = 5

        def ensure_output_dir(self, value=None):
            from pathlib import Path
            path = Path(value or self.output_dir)
            path.mkdir(parents=True, exist_ok=True)
            return path

    candidate = ImageCandidate(id="p1:1", platform=Platform.DOUYIN, image_url="https://img.test/1.jpg", creator_id="sec-1", post_id="p1", media_index=1)

    class Sources:
        async def fetch_creator(self, request):
            return CreatorSourceResult(identity=_identity(), items=[candidate], posts_fetched=1, post_ids=("p1",), pages_fetched=1)

    class Downloader:
        async def download_many(self, *args, **kwargs):
            raise AssertionError("download should not run when download=false")

    async def run():
        service = CreatorImageService(Settings(), Sources(), Downloader())
        result = await service.fetch(CreatorFetchRequest(platform=Platform.DOUYIN, creator_id="Gracebb0722", max_images=1, download=False, output_dir=str(tmp_path / "out"), resume=False))
        assert result["error"] is None
        assert result["semantic_applied"] is False
        assert result["vision_applied"] is False
        assert result["items"][0]["creator_id"] == "sec-1"

    asyncio.run(run())


def test_creator_default_mode_does_not_run_object_filter(tmp_path):
    class Settings:
        cache_path = str(tmp_path / "cache.sqlite3")
        output_dir = str(tmp_path / "out")
        creator_timeout_seconds = 5

        def ensure_output_dir(self, value=None):
            from pathlib import Path
            path = Path(value or self.output_dir)
            path.mkdir(parents=True, exist_ok=True)
            return path

    candidate = ImageCandidate(id="p1", platform=Platform.DOUYIN, image_url="https://img.test/1.jpg", creator_id="sec-1", post_id="p1", media_index=1)

    class Sources:
        async def fetch_creator(self, request):
            return CreatorSourceResult(identity=_identity(), items=[candidate], posts_fetched=1, post_ids=("p1",), pages_fetched=1)

    class Detector:
        configured = True
        async def inspect(self, *args):
            raise AssertionError("object detector must not run in default account mode")

    async def run():
        service = CreatorImageService(Settings(), Sources(), object(), object_detector=Detector())
        result = await service.fetch(CreatorFetchRequest(platform=Platform.DOUYIN, creator_id="Gracebb0722", max_images=1, download=False, output_dir=str(tmp_path / "out"), resume=False))
        assert result["items"]
        assert result["semantic_requested"] is False
        assert result["object_detection_applied"] is False

    asyncio.run(run())


def test_creator_required_object_filter_fails_closed_without_detector(tmp_path):
    class Settings:
        cache_path = str(tmp_path / "cache.sqlite3")
        output_dir = str(tmp_path / "out")
        creator_timeout_seconds = 5
        def ensure_output_dir(self, value=None):
            from pathlib import Path
            path = Path(value or self.output_dir); path.mkdir(parents=True, exist_ok=True); return path

    candidate = ImageCandidate(id="p1", platform=Platform.DOUYIN, image_url="https://img.test/1.jpg", creator_id="sec-1", post_id="p1", media_index=1)
    class Sources:
        async def fetch_creator(self, request):
            return CreatorSourceResult(identity=_identity(), items=[candidate], posts_fetched=1, post_ids=("p1",), pages_fetched=1)

    async def run():
        service = CreatorImageService(Settings(), Sources(), object())
        result = await service.fetch(CreatorFetchRequest(platform=Platform.DOUYIN, creator_id="Gracebb0722", content_query="只要人物穿搭，排除风景", filter_mode="required", download=False, output_dir=str(tmp_path / "out"), resume=False))
        assert result["items"] == []
        assert result["error"]["code"] == "content_filter_required"
        assert result["object_detection_applied"] is False

    asyncio.run(run())


def test_creator_optional_object_filter_keeps_detector_decisions(tmp_path):
    class Settings:
        cache_path = str(tmp_path / "cache.sqlite3")
        output_dir = str(tmp_path / "out")
        creator_timeout_seconds = 5
        def ensure_output_dir(self, value=None):
            from pathlib import Path
            path = Path(value or self.output_dir); path.mkdir(parents=True, exist_ok=True); return path

    items = [
        ImageCandidate(id="person", platform=Platform.DOUYIN, image_url="https://img.test/person.jpg", creator_id="sec-1", post_id="p1", media_index=1),
        ImageCandidate(id="landscape", platform=Platform.DOUYIN, image_url="https://img.test/landscape.jpg", creator_id="sec-1", post_id="p2", media_index=1),
    ]
    class Sources:
        async def fetch_creator(self, request):
            return CreatorSourceResult(identity=_identity(), items=items, posts_fetched=2, post_ids=("p1", "p2"), pages_fetched=1)
    class Detector:
        configured = True
        async def inspect(self, values, spec, fail_closed=False):
            return values[:1], {"object_detection_applied": True, "object_detection_error": None, "object_decisions": {}, "object_rejected": 1, "object_unverified": 0, "object_backend": "fake"}

    async def run():
        service = CreatorImageService(Settings(), Sources(), object(), object_detector=Detector())
        result = await service.fetch(CreatorFetchRequest(platform=Platform.DOUYIN, creator_id="Gracebb0722", max_images=2,
            content_query="只要人物穿搭，排除风景", filter_mode="optional", download=False, output_dir=str(tmp_path / "out"), resume=False))
        assert [item["id"] for item in result["items"]] == ["person"]
        assert result["object_detection_applied"] is True
        assert result["object_rejected"] == 1

    asyncio.run(run())


def test_creator_required_object_filter_reports_when_all_items_are_rejected(tmp_path):
    class Settings:
        cache_path = str(tmp_path / "cache.sqlite3")
        output_dir = str(tmp_path / "out")
        creator_timeout_seconds = 5

        def ensure_output_dir(self, value=None):
            from pathlib import Path
            path = Path(value or self.output_dir); path.mkdir(parents=True, exist_ok=True); return path

    candidate = ImageCandidate(id="scene", platform=Platform.DOUYIN, image_url="https://img.test/scene.jpg", creator_id="sec-1", post_id="p1", media_index=1)

    class Sources:
        async def fetch_creator(self, request):
            return CreatorSourceResult(identity=_identity(), items=[candidate], posts_fetched=1, post_ids=("p1",), pages_fetched=1)

    class Detector:
        configured = True

        async def inspect(self, values, spec, fail_closed=False):
            return [], {
                "object_detection_applied": True, "object_detection_error": None,
                "object_decisions": {candidate.id: {"content_decision": "rejected"}},
                "object_rejected": 1, "object_unverified": 0, "object_backend": "fake",
            }

    async def run():
        service = CreatorImageService(Settings(), Sources(), object(), object_detector=Detector())
        result = await service.fetch(CreatorFetchRequest(
            platform=Platform.DOUYIN, creator_id="Gracebb0722", max_images=1,
            content_query="只要人物", filter_mode="required", download=False,
            output_dir=str(tmp_path / "out"), resume=False,
        ))
        assert result["items"] == []
        assert result["error"]["code"] == "content_filter_required"
        assert "no image matched" in result["error"]["message"]

    asyncio.run(run())


def test_creator_object_filter_timeout_returns_without_blocking(tmp_path):
    class Settings:
        cache_path = str(tmp_path / "cache.sqlite3")
        output_dir = str(tmp_path / "out")
        creator_timeout_seconds = 5
        object_filter_timeout_seconds = 0.05
        def ensure_output_dir(self, value=None):
            from pathlib import Path
            path = Path(value or self.output_dir); path.mkdir(parents=True, exist_ok=True); return path

    candidate = ImageCandidate(id="p1", platform=Platform.DOUYIN, image_url="https://img.test/1.jpg", creator_id="sec-1", post_id="p1", media_index=1)
    class Sources:
        async def fetch_creator(self, request):
            return CreatorSourceResult(identity=_identity(), items=[candidate], posts_fetched=1, post_ids=("p1",), pages_fetched=1)
    class Detector:
        configured = True
        async def inspect(self, *args, **kwargs):
            await asyncio.sleep(1)
            return [candidate], {"object_detection_applied": True}

    async def run():
        service = CreatorImageService(Settings(), Sources(), object(), object_detector=Detector())
        started = asyncio.get_running_loop().time()
        result = await service.fetch(CreatorFetchRequest(platform=Platform.DOUYIN, creator_id="Gracebb0722", max_images=1,
            content_query="只要人物", filter_mode="optional", download=False, output_dir=str(tmp_path / "out"), resume=False))
        assert asyncio.get_running_loop().time() - started < 0.5
        assert result["items"]
        assert result["object_detection_applied"] is False
        assert "time budget" in result["filter_warning"]

    asyncio.run(run())


def test_creator_resume_keeps_cumulative_counts_when_pending_images_remain(tmp_path):
    class Settings:
        cache_path = str(tmp_path / "cache.sqlite3")
        output_dir = str(tmp_path / "out")
        creator_timeout_seconds = 5

        def ensure_output_dir(self, value=None):
            from pathlib import Path
            path = Path(value or self.output_dir)
            path.mkdir(parents=True, exist_ok=True)
            return path

    candidate = ImageCandidate(
        id="p1:1", platform=Platform.DOUYIN, image_url="https://img.test/1.jpg",
        creator_id="sec-1", post_id="p1", media_index=1,
    )

    class Sources:
        calls = 0

        async def fetch_creator(self, request):
            self.calls += 1
            return CreatorSourceResult(
                identity=_identity(), items=[candidate], posts_fetched=1,
                post_ids=("p1",), pages_fetched=1, next_cursor='{"native":"2","offset":0}',
            )

    class Downloader:
        async def download_many(self, *args, **kwargs):
            raise AssertionError("download should not run when download=false")

    async def run():
        sources = Sources()
        service = CreatorImageService(Settings(), sources, Downloader())
        request = CreatorFetchRequest(
            platform=Platform.DOUYIN, creator_id="Gracebb0722", max_images=1,
            download=False, output_dir=str(tmp_path / "out"), resume=True,
        )
        first = await service.fetch(request)
        second = await service.fetch(request)
        assert first["posts_fetched"] == 1
        assert second["posts_fetched"] == 1
        assert second["post_ids"] == ["p1"]
        assert second["pages_fetched"] == 1
        assert sources.calls == 1

    asyncio.run(run())


def test_creator_resume_refreshes_exhausted_source_and_returns_new_work_list(tmp_path):
    class Settings:
        cache_path = str(tmp_path / "cache.sqlite3")
        output_dir = str(tmp_path / "out")
        creator_timeout_seconds = 5

        def ensure_output_dir(self, value=None):
            from pathlib import Path
            path = Path(value or self.output_dir)
            path.mkdir(parents=True, exist_ok=True)
            return path

    first = ImageCandidate(
        id="old:1", platform=Platform.DOUYIN, image_url="https://img.test/old.jpg",
        creator_id="sec-1", post_id="old", media_index=1,
        title="旧作品", published_at="2026-10-01T00:00:00Z",
    )
    second = ImageCandidate(
        id="new:1", platform=Platform.DOUYIN, image_url="https://img.test/new.jpg",
        creator_id="sec-1", post_id="new", media_index=1,
        title="新作品", published_at="2026-10-03T00:00:00Z",
    )

    class Sources:
        calls = 0

        async def fetch_creator(self, request):
            self.calls += 1
            item = first if self.calls == 1 else second
            return CreatorSourceResult(
                identity=_identity(), items=[item], posts_fetched=1,
                post_ids=(item.post_id,), pages_fetched=1,
            )

    class Downloader:
        async def download_many(self, items, *args, **kwargs):
            return [
                DownloadRecord(
                    candidate_id=item.id, platform=item.platform, image_url=item.image_url,
                    media_type=item.media_type, status="downloaded",
                )
                for item in items
            ]

    async def run():
        sources = Sources()
        service = CreatorImageService(Settings(), sources, Downloader())
        request = CreatorFetchRequest(
            platform=Platform.DOUYIN, creator_id="Gracebb0722", max_images=1,
            download=True, output_dir=str(tmp_path / "out"), resume=True,
        )
        first_result = await service.fetch(request)
        second_result = await service.fetch(request)
        return sources, first_result, second_result

    sources, first_result, second_result = asyncio.run(run())
    assert sources.calls == 2
    assert first_result["works"][0]["work_id"] == "old"
    assert second_result["works"][0]["work_id"] == "new"
    assert second_result["work_types"] == {"image": 1, "video": 0, "mixed": 0}


def test_creator_service_continues_source_cursor_until_target_is_filled(tmp_path):
    class Settings:
        cache_path = str(tmp_path / "cache.sqlite3")
        output_dir = str(tmp_path / "out")
        creator_timeout_seconds = 5

        def ensure_output_dir(self, value=None):
            from pathlib import Path
            path = Path(value or self.output_dir)
            path.mkdir(parents=True, exist_ok=True)
            return path

    class Sources:
        calls = []

        async def fetch_creator(self, request):
            page = len(self.calls) + 1
            self.calls.append(request.cursor)
            item = ImageCandidate(
                id=f"p{page}:1", platform=Platform.DOUYIN,
                image_url=f"https://img.test/{page}.jpg", creator_id="sec-1",
                post_id=f"p{page}", media_index=1,
            )
            return CreatorSourceResult(
                identity=_identity(), items=[item], posts_fetched=1,
                post_ids=(item.post_id,), pages_fetched=1,
                next_cursor=pack_cursor(page + 1) if page < 3 else None,
            )

    async def run():
        sources = Sources()
        service = CreatorImageService(Settings(), sources, object())
        result = await service.fetch(CreatorFetchRequest(
            platform=Platform.DOUYIN, creator_id="Gracebb0722",
            max_posts=3, max_images=3, download=False, resume=False,
        ))
        return sources, result

    sources, result = asyncio.run(run())
    assert sources.calls == [None, pack_cursor(2), pack_cursor(3)]
    assert [item["post_id"] for item in result["items"]] == ["p1", "p2", "p3"]
    assert result["pages_fetched"] == 3


def test_creator_service_reports_each_page_and_pagination_stop_reason(tmp_path):
    class Settings:
        cache_path = str(tmp_path / "cache.sqlite3")
        output_dir = str(tmp_path / "out")
        creator_timeout_seconds = 5

        def ensure_output_dir(self, value=None):
            from pathlib import Path
            path = Path(value or self.output_dir)
            path.mkdir(parents=True, exist_ok=True)
            return path

    class Sources:
        calls = 0

        async def fetch_creator(self, request):
            self.calls += 1
            page = self.calls
            item = ImageCandidate(
                id=f"p{page}:1", platform=Platform.DOUYIN,
                image_url=f"https://img.test/{page}.jpg", creator_id="sec-1",
                post_id=f"p{page}", media_index=1,
            )
            return CreatorSourceResult(
                identity=_identity(), items=[item], posts_fetched=1,
                post_ids=(item.post_id,), pages_fetched=1,
                next_cursor=pack_cursor(2) if page == 1 else None,
            )

    events = []

    async def run():
        service = CreatorImageService(Settings(), Sources(), object())
        with progress_context(events.append):
            return await service.fetch(CreatorFetchRequest(
                platform=Platform.DOUYIN, creator_id="Gracebb0722",
                max_posts=5, max_images=10, download=False, resume=False,
            ))

    result = asyncio.run(run())
    page_events = [event for event in events if event.get("pages_fetched") in {1, 2}]
    assert {event["pages_fetched"] for event in page_events} == {1, 2}
    assert any(event.get("stop_reason") == "source_exhausted" for event in events)
    assert result["current_pages_fetched"] == 2
    assert result["current_posts_fetched"] == 2
    assert result["current_pagination_stop_reason"] == "source_exhausted"


def test_creator_download_replaces_duplicate_candidates_from_the_same_job(tmp_path):
    class Settings:
        cache_path = str(tmp_path / "cache.sqlite3")
        output_dir = str(tmp_path / "out")
        creator_timeout_seconds = 5

        def ensure_output_dir(self, value=None):
            from pathlib import Path
            path = Path(value or self.output_dir)
            path.mkdir(parents=True, exist_ok=True)
            return path

    items = [
        ImageCandidate(
            id=f"p{index}:1", platform=Platform.DOUYIN,
            image_url=f"https://img.test/{index}.jpg", creator_id="sec-1",
            post_id=f"p{index}", media_index=1,
        )
        for index in range(1, 4)
    ]

    class Sources:
        async def fetch_creator(self, request):
            return CreatorSourceResult(
                identity=_identity(), items=items, posts_fetched=3,
                post_ids=tuple(item.post_id for item in items), pages_fetched=1,
            )

    class Downloader:
        calls = []

        async def download_many(self, batch, *args, **kwargs):
            self.calls.append([item.id for item in batch])
            return [
                DownloadRecord(
                    candidate_id=item.id, platform=item.platform,
                    image_url=item.image_url,
                    status="duplicate" if item.id == "p1:1" else "downloaded",
                )
                for item in batch
            ]

    async def run():
        downloader = Downloader()
        service = CreatorImageService(Settings(), Sources(), downloader)
        result = await service.fetch(CreatorFetchRequest(
            platform=Platform.DOUYIN, creator_id="Gracebb0722",
            max_posts=3, max_images=2, download=True, resume=False,
        ))
        return downloader, result

    downloader, result = asyncio.run(run())
    assert downloader.calls == [["p1:1", "p2:1"], ["p3:1"]]
    assert [record["status"] for record in result["downloads"]] == ["duplicate", "downloaded", "downloaded"]
    assert len(result["items"]) == 3


def test_creator_videos_download_in_sequential_replacement_batches(monkeypatch, tmp_path):
    monkeypatch.setenv("VIDEO_DOWNLOAD_BATCH_SIZE", "3")
    monkeypatch.setenv("VIDEO_DOWNLOAD_CONCURRENCY", "1")

    class Settings:
        cache_path = str(tmp_path / "cache.sqlite3")
        output_dir = str(tmp_path / "out")
        creator_timeout_seconds = 5

        def ensure_output_dir(self, value=None):
            from pathlib import Path
            path = Path(value or self.output_dir)
            path.mkdir(parents=True, exist_ok=True)
            return path

    items = [
        ImageCandidate(
            id=f"v{index}", platform=Platform.DOUYIN,
            image_url=f"https://video.test/{index}.mp4", media_type="video",
            creator_id="sec-1", post_id=f"p{index}", media_index=1,
        )
        for index in range(1, 7)
    ]

    class Sources:
        async def fetch_creator(self, request):
            return CreatorSourceResult(
                identity=_identity(), items=items, posts_fetched=6,
                post_ids=tuple(item.post_id for item in items), pages_fetched=1,
            )

    class Downloader:
        def __init__(self):
            self.calls = []

        async def download_many(self, batch, output, concurrency, *args, **kwargs):
            self.calls.append(([item.id for item in batch], concurrency, kwargs.get("resume")))
            return [
                DownloadRecord(
                    candidate_id=item.id, platform=item.platform,
                    image_url=item.image_url, media_type="video",
                    status="duplicate" if item.id == "v1" else "downloaded",
                )
                for item in batch
            ]

    async def run():
        downloader = Downloader()
        service = CreatorImageService(Settings(), Sources(), downloader)
        result = await service.fetch(CreatorFetchRequest(
            platform=Platform.DOUYIN, creator_id="Gracebb0722",
            max_posts=6, max_images=5, max_videos=5,
            media_type="videos", download=True, resume=False,
            max_concurrency=5,
        ))
        return downloader, result

    downloader, result = asyncio.run(run())
    assert downloader.calls == [
        (["v1", "v2", "v3"], 1, False),
        (["v4", "v5", "v6"], 1, True),
    ]
    assert sum(record["status"] == "downloaded" for record in result["downloads"]) == 5


def test_creator_respects_user_deletions_across_runs(tmp_path):
    """The manifest is the download ledger: a file the user deleted stays
    deleted — it must not be silently downloaded again."""
    class Settings:
        cache_path = str(tmp_path / "cache.sqlite3")
        output_dir = str(tmp_path / "out")
        creator_timeout_seconds = 5

        def ensure_output_dir(self, value=None):
            path = Path(value or self.output_dir)
            path.mkdir(parents=True, exist_ok=True)
            return path

    item = ImageCandidate(id="p1:1", platform=Platform.DOUYIN, image_url="https://img.test/1.jpg", creator_id="sec-1", post_id="p1", media_index=1)

    class Sources:
        async def fetch_creator(self, request):
            return CreatorSourceResult(identity=_identity(), items=[item], posts_fetched=1, post_ids=("p1",), pages_fetched=1)

    class Downloader:
        calls = 0
        async def download_many(self, batch, *args, **kwargs):
            self.calls += 1
            path = Path(args[0]) / "images" / "p1.jpg"
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(b"ok")
            return [DownloadRecord(
                candidate_id=batch[0].id, platform=Platform.DOUYIN,
                image_url=batch[0].image_url, path=str(path),
                sha256=__import__("hashlib").sha256(b"ok").hexdigest(),
                status="downloaded")]

    async def run():
        downloader = Downloader()
        service = CreatorImageService(Settings(), Sources(), downloader)
        request = CreatorFetchRequest(platform=Platform.DOUYIN, creator_id="Gracebb0722", max_posts=1, max_images=1, download=True, resume=True)
        first = await service.fetch(request)
        assert first["downloads"][0]["status"] == "downloaded"
        deleted_file = Path(first["downloads"][0]["path"])
        deleted_file.unlink()  # the user deletes an image they did not like

        second = await service.fetch(request)
        assert downloader.calls == 1  # the deleted image is not re-downloaded
        assert not deleted_file.exists()
        return second

    second = asyncio.run(run())
    assert [str(record.get("path") or "") for record in second.get("downloads", [])] == []


def test_creator_nickname_run_hands_the_folder_account_to_the_source(tmp_path):
    """Once a nickname folder holds one account, later runs name that account
    to the source instead of relying on Douyin's user search, and the
    checkpoint of the job does not change because of it."""
    class Settings:
        cache_path = str(tmp_path / "cache.sqlite3")
        output_dir = str(tmp_path / "out")
        creator_timeout_seconds = 5

        def ensure_output_dir(self, value=None):
            path = Path(value or self.output_dir)
            path.mkdir(parents=True, exist_ok=True)
            return path

    class Sources:
        requests = []

        async def fetch_creator(self, request):
            self.requests.append(request)
            return CreatorSourceResult(identity=_identity(), items=[], posts_fetched=0, post_ids=(), pages_fetched=0)

    class Downloader:
        async def download_many(self, batch, *args, **kwargs):
            return []

    async def run():
        service = CreatorImageService(Settings(), Sources(), Downloader())
        request = CreatorFetchRequest(platform=Platform.DOUYIN, creator_name="放学小野猪", max_posts=1, max_images=1, download=False, resume=False)
        first = await service.fetch(request)
        # A keyword run filled this folder in the meantime: its manifest names the account.
        output = tmp_path / "out" / "douyin" / "放学小野猪"
        output.mkdir(parents=True, exist_ok=True)
        for creator_id in ("sec-1", "sec-1"):
            (output / "manifest.jsonl").open("a", encoding="utf-8").write(json.dumps({
                "status": "downloaded", "creator_id": creator_id, "post_id": "p1",
                "media_type": "image", "media_index": 1, "path": str(output / "images" / "p1.jpg"),
            }) + "\n")
        second = await service.fetch(request)
        # Two accounts in one folder name neither of them.
        (output / "manifest.jsonl").open("a", encoding="utf-8").write(json.dumps({
            "status": "downloaded", "creator_id": "sec-2", "post_id": "p2",
            "media_type": "image", "media_index": 1, "path": str(output / "images" / "p2.jpg"),
        }) + "\n")
        await service.fetch(request)
        return first["checkpoint"], second["checkpoint"]

    first_checkpoint, second_checkpoint = asyncio.run(run())
    assert [request.known_creator_id for request in Sources.requests] == [None, "sec-1", None]
    assert second_checkpoint == first_checkpoint


def test_creator_resume_advances_its_own_checkpoint(tmp_path):
    """A resumed run must save back under its own checkpoint key. The catalog
    loop once reused ``key`` as its loop variable, so a resumed run was stored
    under a media key and the real checkpoint stayed frozen at its first run:
    every later run re-selected the same batch and never reached new media."""
    class Settings:
        cache_path = str(tmp_path / "cache.sqlite3")
        output_dir = str(tmp_path / "out")
        creator_timeout_seconds = 5

        def ensure_output_dir(self, value=None):
            path = Path(value or self.output_dir)
            path.mkdir(parents=True, exist_ok=True)
            return path

    candidates = [
        ImageCandidate(id=f"p{index}:1", platform=Platform.DOUYIN, image_url=f"https://img.test/{index}.jpg",
                       creator_id="sec-1", post_id=f"p{index}", media_index=1)
        for index in range(1, 7)
    ]

    class Sources:
        async def fetch_creator(self, request):
            return CreatorSourceResult(identity=_identity(), items=candidates, posts_fetched=len(candidates),
                                       post_ids=tuple(item.post_id for item in candidates), pages_fetched=1)

    class Downloader:
        runs = []

        async def download_many(self, batch, *args, **kwargs):
            self.runs.append([item.post_id for item in batch])
            return [DownloadRecord(candidate_id=item.id, platform=Platform.DOUYIN, image_url=item.image_url,
                                   path=str(tmp_path / f"{item.id}.jpg"), status="downloaded") for item in batch]

    async def run():
        downloader = Downloader()
        service = CreatorImageService(Settings(), Sources(), downloader)
        request = CreatorFetchRequest(platform=Platform.DOUYIN, creator_id="Gracebb0722",
                                      max_posts=6, max_images=2, download=True, resume=True)
        for _ in range(3):
            await service.fetch(request)
        return downloader.runs

    assert asyncio.run(run()) == [["p1", "p2"], ["p3", "p4"], ["p5", "p6"]]
    with sqlite3.connect(str(tmp_path / "cache.sqlite3")) as db:
        assert db.execute("SELECT COUNT(*) FROM creator_jobs").fetchone()[0] == 1


def test_creator_protocol_accepts_xhs_notes():
    from social_image_mcp.creator_protocol import CreatorCollector, creator_items, native_author_id
    from social_image_mcp.models import CreatorFetchRequest, CreatorIdentity, Platform

    identity = CreatorIdentity(
        platform=Platform.XHS, requested_id="abc123", canonical_id="abc123",
        source="media-crawler", matched_by="profile_url",
    )
    detail = {
        "note_id": "note1", "title": "穿搭", "user": {"user_id": "abc123", "nickname": "n"},
        "image_list": [{"url_default": "https://sns-img.example/1.jpg"}],
        "time": 1730000000000,
    }
    assert native_author_id("xhs", detail) == "abc123"
    items = creator_items("xhs", detail, identity, covers=False)
    assert items and items[0]["image_url"] == "https://sns-img.example/1.jpg"
    assert items[0]["creator_id"] == "abc123"

    request = CreatorFetchRequest(platform=Platform.XHS, profile_url="https://www.xiaohongshu.com/user/profile/abc123", download=False)
    collector = CreatorCollector(identity, request)
    assert collector.consume([detail], "cursor-1", True)
    assert collector.posts_fetched == 1
    assert collector.items and collector.items[0]["post_id"] == "note1"


def _write_manifest_entry(output, item, status="downloaded"):
    import hashlib
    import json
    path = output / f"{item.post_id or item.id}.jpg"
    path.write_bytes(b"fake-image-bytes")
    record = DownloadRecord(
        candidate_id=item.id, platform=item.platform, image_url=item.image_url,
        media_type=item.media_type, path=str(path),
        sha256=hashlib.sha256(path.read_bytes()).hexdigest(),
        size_bytes=path.stat().st_size, width=800, height=600,
        status=status, post_id=item.post_id, media_index=item.media_index,
    )
    with (output / "manifest.jsonl").open("a", encoding="utf-8") as handle:
        handle.write(json.dumps(record.model_dump(mode="json"), ensure_ascii=False) + "\n")
    return record


def test_incremental_run_skips_owned_media_and_downloads_only_new(tmp_path):
    class Settings:
        cache_path = str(tmp_path / "cache.sqlite3")
        output_dir = str(tmp_path / "out")
        creator_timeout_seconds = 5

        def ensure_output_dir(self, value=None):
            from pathlib import Path
            path = Path(value or self.output_dir)
            path.mkdir(parents=True, exist_ok=True)
            return path

    output = tmp_path / "out"
    first = ImageCandidate(id="p1", platform=Platform.DOUYIN, image_url="https://img.test/1.jpg", creator_id="sec-1", post_id="p1", media_index=1)
    old = ImageCandidate(id="p1", platform=Platform.DOUYIN, image_url="https://img.test/1.jpg", creator_id="sec-1", post_id="p1", media_index=1)
    new = ImageCandidate(id="p2", platform=Platform.DOUYIN, image_url="https://img.test/2.jpg", creator_id="sec-1", post_id="p2", media_index=1)

    class Sources:
        def __init__(self, items):
            self.items = items

        async def fetch_creator(self, request):
            return CreatorSourceResult(identity=_identity(), items=self.items, posts_fetched=len(self.items), post_ids=tuple(item.post_id for item in self.items), pages_fetched=1)

    class Downloader:
        def __init__(self):
            self.batches = []

        async def download_many(self, items, *args, **kwargs):
            self.batches.append([item.id for item in items])
            records = []
            for item in items:
                records.append(_write_manifest_entry(output, item))
            return records

    async def run():
        downloader = Downloader()
        service = CreatorImageService(Settings(), Sources([first]), downloader)
        first_result = await service.fetch(CreatorFetchRequest(
            platform=Platform.DOUYIN, creator_id="Gracebb0722", max_images=1,
            download=True, output_dir=str(output), resume=False))
        assert first_result["error"] is None
        assert downloader.batches == [["p1"]]

        downloader = Downloader()
        service = CreatorImageService(Settings(), Sources([old, new]), downloader)
        second_result = await service.fetch(CreatorFetchRequest(
            platform=Platform.DOUYIN, creator_id="Gracebb0722", max_images=2,
            download=True, output_dir=str(output), resume=True))
        assert second_result["error"] is None
        # The already-owned p1 must not re-enter the queue or consume quota.
        assert downloader.batches == [["p2"]]
        assert [item["id"] for item in second_result["items"]] == ["p2"]

    asyncio.run(run())
