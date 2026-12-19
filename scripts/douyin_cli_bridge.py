from __future__ import annotations

"""Metadata-only bridge for the GitHub dy-cli project.

The dy-cli repository owns Douyin request signing, search and detail parsing.
This bridge only converts its native records into the MCP JSON contract; image
bytes are still downloaded and validated by social-image-mcp.
"""

import argparse
import asyncio
import json
import os
import shutil
import subprocess
import sys
import time
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, quote, urlparse


ROOT = Path(__file__).resolve().parents[1]
DY_ROOT = Path(os.getenv("DY_CLI_ROOT") or ROOT / "third_party" / "dy-cli").expanduser().resolve()
DY_SRC = DY_ROOT / "src"
if str(DY_SRC) not in sys.path:
    sys.path.insert(0, str(DY_SRC))

SRC = ROOT / "src"
if str(SRC) not in sys.path:
    sys.path.insert(0, str(SRC))

from social_image_mcp.bridge_utils import emit_bridge_result, normalize_native_record
from social_image_mcp.accounts import cookie_header, read_session, session_path
from social_image_mcp.creator_protocol import CreatorCollector, douyin_identity
from social_image_mcp.models import CreatorFetchRequest, SearchRequest


def _configure_stdio() -> None:
    """Keep JSON output valid on Windows consoles using a legacy code page."""
    for stream in (sys.stdout, sys.stderr):
        try:
            stream.reconfigure(encoding="utf-8", errors="replace")
        except (AttributeError, ValueError):
            pass


async def _launch_browser(playwright: Any, options: dict[str, Any]) -> Any:
    """Launch Chromium, or an installed Edge/Chrome when it is not available.

    start_app.ps1 hands the desktop app a browser channel, but MCP and CLI
    launches get none, and a fresh install has not downloaded Playwright's
    bundled Chromium yet. The system browser serves the same pages.
    """
    candidates = [dict(options)]
    if "executable_path" not in options:
        candidates += [{**options, "channel": channel} for channel in ("msedge", "chrome")]
    message = ""
    for index, candidate in enumerate(candidates):
        try:
            return await playwright.chromium.launch(**candidate)
        except Exception as exc:
            message = str(exc)
            # Only a missing browser justifies another one; any other failure
            # of the configured launch is reported as it always was.
            if index == 0 and "Executable doesn't exist" not in message and "channel" not in message.lower():
                raise
    raise RuntimeError(f"no usable browser for the Douyin browser route: {message.splitlines()[0][:200]}")


def _configure_browser_runtime() -> None:
    """Use an installed Edge channel when Playwright's bundled Chromium is absent."""
    channel = os.getenv("DOUYIN_BROWSER_CHANNEL") or os.getenv("BROWSER_CHANNEL")
    executable = os.getenv("DOUYIN_BROWSER_PATH") or os.getenv("MEDIA_CRAWLER_BROWSER_PATH")
    try:
        import dy_cli.utils.signature as signature
        from playwright.async_api import async_playwright
    except Exception:
        return
    if getattr(signature, "_codex_browser_runtime", False):
        return

    async def get_sign_page():
        if signature._SIGN_PAGE and not signature._SIGN_PAGE.is_closed():
            return signature._SIGN_PAGE
        signature._SIGN_PW = await async_playwright().start()
        options: dict[str, Any] = {"headless": True}
        if channel:
            options["channel"] = channel
        elif executable:
            options["executable_path"] = executable
        browser = await _launch_browser(signature._SIGN_PW, options)
        context = await browser.new_context()
        page = await context.new_page()
        await page.goto("https://www.douyin.com/", wait_until="domcontentloaded")
        await page.wait_for_timeout(1200)
        signature._SIGN_PAGE = page
        return page

    async def close_sign_page():
        page = signature._SIGN_PAGE
        driver = getattr(signature, "_SIGN_PW", None)
        signature._SIGN_PAGE = None
        signature._SIGN_PW = None
        try:
            if page and not page.is_closed():
                browser = page.context.browser
                await page.close()
                if browser:
                    await browser.close()
        finally:
            if driver:
                await driver.stop()

    signature.get_sign_page = get_sign_page
    signature.close_sign_page = close_sign_page
    signature._codex_browser_runtime = True


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="dy-cli JSON bridge")
    parser.add_argument("--query", default="")
    parser.add_argument("--item-id", default="")
    parser.add_argument("--url", default="")
    parser.add_argument("--limit", type=int, default=20)
    parser.add_argument("--account", default=None)
    parser.add_argument("--health-check", action="store_true", help="Run a lightweight authenticated source check")
    return parser


def _cache_path() -> Path:
    configured = os.getenv("DY_CLI_RESULT_CACHE")
    path = Path(configured).expanduser() if configured else Path(".cache") / "dy-cli-results.json"
    return path if path.is_absolute() else ROOT / path


def _load_cached_items(item_id: str, max_age_seconds: int = 6 * 60 * 60, *, media_type: str = "images") -> list[dict[str, Any]]:
    path = _cache_path()
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
        entry = payload.get(item_id) if isinstance(payload, dict) else None
        if not isinstance(entry, dict) or time.time() - float(entry.get("saved_at", 0)) > max_age_seconds:
            return []
        if entry.get("media_type", "images") != media_type:
            return []
        items = entry.get("items")
        return items if isinstance(items, list) and all(isinstance(item, dict) for item in items) else []
    except (OSError, ValueError, TypeError):
        return []


def _save_cached_items(items: list[dict[str, Any]], *, media_type: str = "images") -> None:
    grouped: dict[str, list[dict[str, Any]]] = {}
    for item in items:
        post_id = str(item.get("post_id") or item.get("id") or "")
        if post_id:
            grouped.setdefault(post_id, []).append(item)
    if not grouped:
        return
    path = _cache_path()
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        existing = json.loads(path.read_text(encoding="utf-8")) if path.exists() else {}
        if not isinstance(existing, dict):
            existing = {}
        now = time.time()
        for post_id, post_items in grouped.items():
            existing[post_id] = {"saved_at": now, "items": post_items, "media_type": media_type}
        # Keep the file bounded while retaining the newest exact-ID entries.
        existing = dict(sorted(existing.items(), key=lambda pair: float(pair[1].get("saved_at", 0)), reverse=True)[:500])
        temporary = path.with_suffix(path.suffix + ".tmp")
        temporary.write_text(json.dumps(existing, ensure_ascii=False), encoding="utf-8")
        os.replace(temporary, path)
    except (OSError, TypeError, ValueError):
        # Cache is an optimization; a read-only directory must not break search.
        return


def _records(payload: dict[str, Any]) -> list[dict[str, Any]]:
    rows = payload.get("data") or []
    if not isinstance(rows, list):
        return []
    result: list[dict[str, Any]] = []
    for row in rows:
        if not isinstance(row, dict):
            continue
        aweme = row.get("aweme_info")
        if isinstance(aweme, dict):
            result.append(aweme)
        elif "aweme_id" in row or "images" in row:
            result.append(row)
    return result


def _exact_record(records: list[dict[str, Any]], item_id: str) -> dict[str, Any] | None:
    for record in records:
        if str(record.get("aweme_id") or record.get("awemeId") or record.get("id") or "") == item_id:
            return record
    return None


def _raise_for_empty_search(payload: dict[str, Any], media_type: str = "images") -> None:
    nil_info = payload.get("search_nil_info") or {}
    nil_type = nil_info.get("search_nil_type") if isinstance(nil_info, dict) else None
    if nil_type == "verify_check":
        raise RuntimeError("抖音触发 verify_check，本次请求未获得候选；请稍后重试或先使用作品 URL/ID")


def _search_galleries(client: Any, query: str, media_type: str, limit: int, max_posts: int | None = None, attempts_out: list[dict[str, Any]] | None = None) -> tuple[dict[str, Any], list[list[dict[str, Any]]]]:
    """Page one authenticated session until quota or the post budget is exhausted."""
    search_types = {
        "images": ("atlas", "general"),
        "videos": ("general", "video"),
        "all": ("general", "atlas", "video"),
    }.get(media_type, ("general",))
    attempts: list[dict[str, Any]] = []
    galleries: list[list[dict[str, Any]]] = []
    seen_posts: set[str] = set()
    post_budget = max(1, min(max_posts or limit, 500))
    page_size = min(10, post_budget)
    last_payload: dict[str, Any] = {}
    for offset in range(0, post_budget, page_size):
        page_had_records = False
        for search_type in search_types:
            count = min(page_size, post_budget - offset)
            payload = client.search(query, search_type=search_type, count=count, offset=offset)
            last_payload = payload
            attempts.append(payload)
            if attempts_out is not None:
                attempts_out.append(payload)
            records = _records(payload)
            page_had_records = page_had_records or bool(records)
            page_galleries: list[list[dict[str, Any]]] = []
            for record in records:
                post_id = str(record.get("aweme_id") or record.get("awemeId") or record.get("id") or "")
                if post_id and post_id in seen_posts:
                    continue
                normalized = normalize_native_record(
                    "douyin", record, "dy-cli", media_type=media_type,
                    include_video_covers=media_type == "images",
                )
                if normalized:
                    page_galleries.append(normalized)
                    if post_id:
                        seen_posts.add(post_id)
            if page_galleries:
                galleries.extend(page_galleries)
                break
        if sum(len(gallery) for gallery in galleries) >= limit:
            break
        if not page_had_records:
            break
        if offset + page_size < post_budget:
            time.sleep(max(0.1, float(os.getenv("DOUYIN_SEARCH_SLEEP_SECONDS", "0.5"))))

    verification = next((
        value for value in attempts
        if isinstance(value.get("search_nil_info"), dict)
        and value["search_nil_info"].get("search_nil_type") == "verify_check"
    ), None)
    if verification and not galleries:
        _raise_for_empty_search(verification, media_type)
    return last_payload, galleries


def _browser_search_endpoint(url: str) -> bool:
    return "/aweme/v1/web/general/search/single/" in url or "/aweme/v1/web/search/item/" in url


def _source_timeout_seconds() -> float:
    try:
        return float(os.getenv("DOUYIN_SOURCE_TIMEOUT_SECONDS") or os.getenv("SOURCE_TIMEOUT_SECONDS") or "45")
    except ValueError:
        return 45.0


async def _search_via_browser(query: str, media_type: str, limit: int, post_budget: int, *, account: str | None = None, known_post_ids: frozenset[str] | set[str] = frozenset(), deadline_seconds: float = 25.0) -> list[list[dict[str, Any]]]:
    """Recover keyword search inside a real logged-in browser.

    The signed API route can be answered with verify_check while the same
    search keeps working on the site itself: the real page generates fresh
    signatures and carries the login context. We only observe the public JSON
    responses the page emits while scrolling -- no challenge is bypassed.
    """
    try:
        from playwright.async_api import async_playwright
    except ModuleNotFoundError as exc:
        if exc.name not in {"playwright", "playwright.async_api"}:
            raise
        raise RuntimeError(
            "浏览器采集依赖 Playwright 未安装；桌面版请重新运行 安装桌面版.bat。"
            "命令行环境请在当前 Python 环境安装 playwright，"
            "再执行 python -m playwright install chromium。"
        ) from exc

    storage_state = _browser_storage_state(account)
    timeout_ms = max(10_000, int(os.getenv("DOUYIN_BROWSER_TIMEOUT_MS", os.getenv("BROWSER_TIMEOUT_MS", "30000"))))
    # Recovery defaults to a visible window regardless of BROWSER_HEADLESS:
    # when Douyin fronts the search page with its captcha intermediate page, a
    # headless browser has no way forward, while a visible one lets the user
    # solve the challenge and the capture continues on its own. Only the
    # dedicated variable turns recovery headless (unattended hosts).
    headless = os.getenv("DOUYIN_SEARCH_RECOVERY_HEADLESS", "false").lower() in {"1", "true", "yes"}
    executable = os.getenv("DOUYIN_BROWSER_PATH") or os.getenv("MEDIA_CRAWLER_BROWSER_PATH")
    budget = max(6.0, min(float(deadline_seconds), timeout_ms / 1000 + 5))
    goto_timeout = max(6_000, min(timeout_ms, int(budget * 1000) - 2_000))

    launch_options: dict[str, Any] = {"headless": headless}
    if executable and Path(executable).is_file():
        launch_options["executable_path"] = executable
    elif os.getenv("DOUYIN_BROWSER_CHANNEL") or os.getenv("BROWSER_CHANNEL"):
        launch_options["channel"] = os.getenv("DOUYIN_BROWSER_CHANNEL") or os.getenv("BROWSER_CHANNEL")

    async with async_playwright() as playwright:
        browser = await _launch_browser(playwright, launch_options)
        context_options: dict[str, Any] = {"viewport": {"width": 1440, "height": 1000}}
        if storage_state:
            context_options["storage_state"] = str(storage_state)
        context = await browser.new_context(**context_options)
        page = await context.new_page()
        captured: list[dict[str, Any]] = []
        capture_tasks: set[asyncio.Task[Any]] = set()

        async def capture(response: Any) -> None:
            if not _browser_search_endpoint(response.url):
                return
            try:
                body = await response.body()
                payload = json.loads(body.decode("utf-8", errors="replace"))
            except Exception:
                return
            if isinstance(payload, dict):
                captured.append(payload)

        def schedule_capture(response: Any) -> None:
            task = asyncio.create_task(capture(response))
            capture_tasks.add(task)
            task.add_done_callback(capture_tasks.discard)

        page.on("response", schedule_capture)
        try:
            search_url = f"https://www.douyin.com/search/{quote(query, safe='')}"
            await page.goto(search_url, wait_until="domcontentloaded", timeout=goto_timeout)
            # The risk control sometimes fronts the whole search page with a
            # captcha intermediate page. A visible window lets the user solve
            # it; a headless one can only report and give up quickly.
            if "验证码" in await page.title():
                if headless:
                    print("dy-cli browser recovery hit the captcha intermediate page in headless mode; "
                          "set DOUYIN_SEARCH_RECOVERY_HEADLESS=0 to solve it manually.", file=sys.stderr)
                    return []
                while time.monotonic() < deadline and "验证码" in await page.title():
                    await page.wait_for_timeout(1500)
                if "验证码" in await page.title():
                    print("dy-cli browser recovery: captcha was not solved in time.", file=sys.stderr)
                    return []
            galleries: list[list[dict[str, Any]]] = []
            seen: set[str] = set(known_post_ids)
            processed = 0
            stale_rounds = 0
            deadline = time.monotonic() + budget
            poll_ms = max(200, int(float(os.getenv("DOUYIN_SEARCH_SLEEP_SECONDS", "0.5")) * 1000))
            while time.monotonic() < deadline:
                while processed < len(captured):
                    payload = captured[processed]
                    processed += 1
                    for record in _records(payload):
                        post_id = str(record.get("aweme_id") or record.get("awemeId") or record.get("id") or "")
                        if post_id and post_id in seen:
                            continue
                        normalized = normalize_native_record(
                            "douyin", record, "dy-cli", media_type=media_type,
                            include_video_covers=media_type == "images",
                        )
                        if post_id:
                            seen.add(post_id)
                        if normalized:
                            galleries.append(normalized)
                    if sum(len(gallery) for gallery in galleries) >= limit or len(galleries) >= post_budget:
                        return galleries
                # The feed loads more posts as the page scrolls; a few idle
                # rounds in a row mean the query is exhausted or challenged.
                if len(captured) == processed and stale_rounds >= 3:
                    break
                stale_rounds = 0 if len(captured) != processed else stale_rounds + 1
                await page.evaluate("window.scrollBy(0, window.innerHeight * 2)")
                await page.wait_for_timeout(poll_ms)
            return galleries
        finally:
            if capture_tasks:
                await asyncio.gather(*capture_tasks, return_exceptions=True)
            await context.close()
            await browser.close()


def _official_cli_path() -> str | None:
    """Locate the official Douyin open CLI executable, if installed."""
    candidates = [
        os.getenv("DOUYIN_OPEN_CLI_BIN"),
        shutil.which("douyin-open-cli"),
        os.path.join(os.getenv("LOCALAPPDATA", ""), "douyin-open-cli", "bin", "douyin-open-cli.exe"),
    ]
    for candidate in candidates:
        if candidate and Path(candidate).is_file():
            return candidate
    return None


def _official_cli_enabled() -> bool:
    """Official discovery is used when the CLI exists and is not switched off."""
    if os.getenv("DOUYIN_OFFICIAL_SEARCH", "").strip().lower() in {"0", "false", "no", "off"}:
        return False
    return _official_cli_path() is not None


def _official_search_rows(query: str, media_type: str, needed: int, known_ids: set[str], budget_seconds: float) -> list[dict[str, Any]]:
    """Discover posts for a keyword through the official open CLI.

    The official search endpoint does not trigger verify_check, so paging it
    recovers keyword runs that the native signed search cannot complete.
    Returns the raw search rows (each keeps its cover/media metadata) in
    discovery order, skipping known posts.
    """
    cli = _official_cli_path()
    if not cli:
        return []
    commands = {"images": ("image-text", "all"), "videos": ("video",), "all": ("all",)}.get(media_type, ("all",))
    deadline = time.monotonic() + max(5.0, budget_seconds)
    sleep_between = max(0.1, min(0.3, float(os.getenv("DOUYIN_SEARCH_SLEEP_SECONDS", "0.5"))))
    found: list[dict[str, Any]] = []
    seen = set(known_ids)
    try:
        for command in commands:
            cursor = 0
            search_id = ""
            for _page in range(6):
                if time.monotonic() >= deadline or len(found) >= needed:
                    break
                arguments = [cli, "search", command, "--keyword", query, "--count", "20", "--output", "json"]
                if search_id:
                    arguments += ["--cursor", str(cursor), "--search-id", search_id]
                completed = subprocess.run(arguments, capture_output=True, text=True, encoding="utf-8", timeout=60)
                payload = json.loads(completed.stdout or "{}")
                if not payload.get("ok"):
                    break
                inner = decode_payload(payload.get("data") or {})
                page_data = decode_payload(inner.get("data") or {})
                # all/video searches list items under "result"; image-text
                # nests them under "data" instead.
                rows = page_data.get("result") or page_data.get("data") or []
                if isinstance(rows, str):
                    rows = decode_payload(rows)
                if not isinstance(rows, list):
                    break
                added = 0
                for row in rows:
                    if not isinstance(row, dict):
                        continue
                    aweme = decode_payload(row.get("aweme_info")) if "aweme_info" in row else row
                    aweme_id = str((aweme or {}).get("aweme_id") or row.get("item_id") or "")
                    if not aweme_id or aweme_id in seen:
                        continue
                    seen.add(aweme_id)
                    found.append({"row": row, "aweme": aweme if isinstance(aweme, dict) else {}, "id": aweme_id})
                    added += 1
                    if len(found) >= needed:
                        break
                if not page_data.get("has_more") or not added:
                    break
                cursor = page_data.get("cursor") or 0
                search_id = str(page_data.get("search_id") or "")
                time.sleep(sleep_between)
            if len(found) >= needed:
                break
    except Exception as exc:  # noqa: BLE001 - discovery is an enhancement; failures fall through
        print(f"douyin-open-cli discovery failed: {exc}", file=sys.stderr)
        return found
    return found


def decode_payload(value):
    if isinstance(value, str) and value[:1] in "{[":
        try:
            return json.loads(value)
        except ValueError:
            return value
    return value


def _urls_of(value):
    """Every URL in a media node (dict with url_list, or a list of such nodes)."""
    value = decode_payload(value)
    if isinstance(value, dict):
        return value.get("url_list") or []
    if isinstance(value, list):
        out = []
        for entry in value:
            entry = decode_payload(entry)
            if isinstance(entry, dict):
                out.extend(entry.get("url_list") or [])
            elif isinstance(entry, str):
                out.append(entry)
        return out
    return []


def _resolve_item_gallery(client: Any, item_id: str, media_type: str) -> list[dict[str, Any]] | None:
    """Resolve one aweme_id into its normalized gallery via the signed detail API."""
    try:
        record = client.get_video_detail(item_id)
    except DouyinAPIError as detail_error:
        # Some regions can search but cannot access the detail API.
        # Retry through search only with an exact aweme_id match; never
        # return a merely similar result for an ID request.
        try:
            payload = client.search(item_id, search_type="atlas" if media_type == "images" else "general", count=20)
            record = _exact_record(_records(payload), item_id)
        except DouyinAPIError:
            record = None
        if not record:
            raise RuntimeError(
                f"抖音作品 {item_id} 详情不可用：{detail_error}；精确搜索也未命中。"
                "请检查作品是否公开，并为 dy-cli 配置可访问抖音的网络代理"
            ) from detail_error
    if not isinstance(record, dict):
        return None
    result = normalize_native_record("douyin", record, "dy-cli", media_type=media_type, include_video_covers=media_type == "images")
    _save_cached_items(result, media_type=media_type)
    return result


def _official_item_gallery(cli: str, aweme_id: str, media_type: str) -> list[dict[str, Any]] | None:
    """Resolve one post's gallery straight from the official CLI detail.

    Image-text posts expose their full gallery (Images[].UrlList, original
    signed CDN addresses) here, so they never need dy-cli's signed detail
    call — the one the verify_check challenge blocks. Video posts expose no
    play address officially.

    Returns (rows, outcome): outcome is "ok", "video-post" (a video work,
    expected content — keep scanning for image posts) or "failed" (the
    request itself broke; counts toward the failure guard).
    """
    try:
        completed = subprocess.run(
            [cli, "video", "get", "--video-id", aweme_id, "--output", "json"],
            capture_output=True, text=True, encoding="utf-8", timeout=60,
        )
        payload = json.loads(completed.stdout or "{}")
    except Exception as exc:  # noqa: BLE001 - network/process trouble says nothing about the post
        print(f"official detail for {aweme_id} failed: {exc}", file=sys.stderr)
        return None, "failed"
    if not payload.get("ok"):
        error = (payload.get("error") or {})
        print(f"official detail for {aweme_id} refused: {str(error.get('message') or '')[:80]}", file=sys.stderr)
        return None, "failed"
    data = decode_payload(payload.get("data") or {})
    inner = decode_payload(data.get("data") or {})
    video_info = decode_payload((inner.get("VideoInfo") or {}).get(aweme_id))
    item_info = (video_info or {}).get("ItemInfo") if isinstance(video_info, dict) else None
    if not isinstance(item_info, dict):
        return None, "failed"
    base = decode_payload(item_info.get("BaseInfo")) or {}
    desc = str(base.get("Desc") or base.get("Caption") or aweme_id)
    share = str((decode_payload(item_info.get("ShareInfo")) or {}).get("Url") or f"https://www.douyin.com/note/{aweme_id}")
    created = str(base.get("CreateTime") or "")
    statistics = decode_payload(item_info.get("StatisticsInfo")) or {}
    engagement = float(statistics.get("DiggCountI64") or 0) + float(statistics.get("CollectCount") or 0)

    rows: list[dict[str, Any]] = []
    if media_type != "videos":
        images = decode_payload(item_info.get("Images")) or []
        for index, image in enumerate(images, start=1):
            image = decode_payload(image)
            urls = (image.get("UrlList") if isinstance(image, dict) else None) or []
            if not urls:
                continue
            rows.append({
                "id": f"{aweme_id}:{index}", "post_id": aweme_id, "media_index": index,
                "image_url": urls[0], "media_type": "image",
                "title": desc, "description": desc, "author": "", "creator_name": "",
                "permalink": share, "published_at": created or None,
                "engagement_score": engagement, "source": "douyin-open-cli",
                "width": image.get("Width"), "height": image.get("Height"),
            })
    if rows:
        return rows, "ok"
    # A video post: no gallery images, but in images mode the cover is a real
    # downloadable photo — exactly what the native search used to include.
    if media_type == "images":
        cover = decode_payload((decode_payload(item_info.get("VideoInfo")) or {}).get("Cover"))
        urls = (cover.get("UrlList") if isinstance(cover, dict) else None) or []
        if urls:
            return [{
                "id": f"{aweme_id}:1", "post_id": aweme_id, "media_index": 1,
                "image_url": urls[0], "media_type": "image",
                "title": desc, "description": desc, "author": "", "creator_name": "",
                "permalink": share, "published_at": created or None,
                "engagement_score": engagement, "source": "douyin-open-cli",
                "width": cover.get("Width"), "height": cover.get("Height"),
            }], "ok"
    return None, "video-post"


def _cover_gallery_from_search_row(aweme: dict[str, Any]) -> list[dict[str, Any]] | None:
    """Build a one-image gallery from a search row's cover, without any
    per-post request: the search response already carries the cover URLs."""
    video = decode_payload(aweme.get("video")) or {}
    urls = urls_of(decode_payload(video.get("cover")))
    if not urls:
        return None
    aweme_id = str(aweme.get("aweme_id") or "")
    desc = str(aweme.get("desc") or aweme_id)
    statistics = decode_payload(aweme.get("statistics")) or {}
    return [{
        "id": f"{aweme_id}:1", "post_id": aweme_id, "media_index": 1,
        "image_url": urls[0], "media_type": "image",
        "title": desc, "description": desc, "author": "", "creator_name": "",
        "permalink": f"https://www.douyin.com/video/{aweme_id}",
        "published_at": str(aweme.get("create_time") or "") or None,
        "engagement_score": float(statistics.get("digg_count") or 0), "source": "douyin-open-cli",
    }]


def _official_search_galleries(client: Any, cli: str, query: str, media_type: str, limit: int, known_ids: set[str], budget_seconds: float, sleep_seconds: float) -> list[list[dict[str, Any]]]:
    """Discover posts through the official CLI, then resolve each gallery.

    Discovery and image-text resolution are both official and risk-control-
    free. Image-text galleries resolve concurrently (four detail calls in
    flight); video covers come straight from the search rows, so a video post
    costs no per-post request at all in images mode. Video posts still need
    dy-cli's signed detail API for their play address in videos/all mode.
    """
    known = set(known_ids)
    total_now = 0
    deadline = time.monotonic() + max(5.0, budget_seconds)
    scan_budget = max(5.0, budget_seconds * 0.45)
    discovered = _official_search_rows(query, media_type, max(limit, 20) * 2, known, scan_budget)
    galleries: list[list[dict[str, Any]]] = []
    detail_targets: list[dict[str, Any]] = []
    dycli_targets: list[str] = []

    for entry in discovered:
        if total_now >= limit or time.monotonic() >= deadline:
            break
        aweme = entry["aweme"]
        images = decode_payload(aweme.get("images")) or []
        if media_type == "videos" or (media_type == "all" and not images):
            # Only dy-cli can produce the play address for video posts.
            dycli_targets.append(entry["id"])
            continue
        if not images:
            # Video post in images mode: the search row's cover is the same
            # image the old flow downloaded after a per-post detail call.
            cover = _cover_gallery_from_search_row(aweme)
            if cover:
                galleries.append(cover)
                total_now += 1
            continue
        # Image-text post: its full gallery only exists in the official
        # detail response — queued for concurrent resolution below.
        detail_targets.append(entry)

    if detail_targets:
        from concurrent.futures import ThreadPoolExecutor
        workers = min(4, len(detail_targets))
        failures = 0
        with ThreadPoolExecutor(max_workers=workers) as pool:
            for entry, outcome in zip(detail_targets, pool.map(
                    lambda target: _official_item_gallery(cli, target["id"], media_type), detail_targets)):
                rows, _outcome = outcome
                if rows:
                    galleries.append(rows)
                    total_now += len(rows)
                else:
                    failures += 1
                    if failures >= 6:
                        break
        if total_now >= limit:
            return galleries

    for aweme_id in dycli_targets:
        if total_now >= limit or time.monotonic() >= deadline:
            break
        try:
            gallery = _resolve_item_gallery(client, aweme_id, media_type)
        except Exception:  # noqa: BLE001 - one unavailable post must not stop the run
            gallery = None
        if gallery:
            galleries.append(gallery)
            total_now += len(gallery)
        time.sleep(max(0.2, sleep_seconds))
    return galleries


def _search_with_recovery(client: Any, query: str, media_type: str, limit: int, *, max_posts: int, account: str | None, seconds_left: float) -> list[list[dict[str, Any]]]:
    """Native search first; browser recovery when challenged or short.

    Douyin answers page two of a keyword search with verify_check while page
    one still works, so a successful-looking native run can silently stop far
    below the requested count. The browser route re-issues the same search in
    a real logged-in page and observes the responses it produces anyway.
    """
    attempts: list[dict[str, Any]] = []
    galleries: list[list[dict[str, Any]]] = []
    api_error: Exception | None = None
    try:
        _, galleries = _search_galleries(client, query, media_type, limit, max_posts=max_posts, attempts_out=attempts)
    except Exception as exc:  # noqa: BLE001 - the recovery path decides below
        api_error = exc
    total_images = sum(len(gallery) for gallery in galleries)
    challenged = any(
        isinstance(payload.get("search_nil_info"), dict)
        and payload["search_nil_info"].get("search_nil_type") == "verify_check"
        for payload in attempts
    )
    short = total_images < limit
    if api_error is None and not challenged and not short:
        return galleries
    # Official open-CLI discovery: no verify_check on its endpoints, so it
    # fills challenged and short native runs before the heavier browser route.
    if _official_cli_enabled() and short:
        official_budget = max(6.0, seconds_left - 6)
        try:
            known_ids = {str(item.get("post_id") or "") for gallery in galleries for item in gallery if isinstance(item, dict)}
            sleep_seconds = max(0.2, float(os.getenv("DOUYIN_SEARCH_SLEEP_SECONDS", "0.5")))
            galleries.extend(_official_search_galleries(
                client, _official_cli_path() or "", query, media_type, limit, known_ids,
                official_budget, sleep_seconds,
            ))
            total_images = sum(len(gallery) for gallery in galleries)
            challenges = [a for a in attempts if isinstance(a.get("search_nil_info"), dict)]
            challenged = any(
                a["search_nil_info"].get("search_nil_type") == "verify_check"
                for a in challenges
            )
        except Exception as official_error:  # noqa: BLE001 - browser recovery remains
            print(f"douyin-open-cli discovery failed: {official_error}", file=sys.stderr)
    if total_images >= limit:
        return galleries
    if not _browser_fallback_enabled():
        if api_error is not None:
            raise api_error
        return galleries
    budget = seconds_left - 4
    if budget < 12:
        if api_error is not None:
            raise RuntimeError(f"dy-cli 关键词搜索被风控拦截，剩余时间不足以进行浏览器恢复: {api_error}") from api_error
        return galleries
    try:
        known = {str(item.get("post_id") or "") for gallery in galleries for item in gallery if isinstance(item, dict)}
        try:
            loop = asyncio.get_event_loop()
        except RuntimeError:
            loop = asyncio.new_event_loop()
            asyncio.set_event_loop(loop)
        extra = loop.run_until_complete(_search_via_browser(
            query, media_type, limit, max_posts,
            account=account, known_post_ids=known, deadline_seconds=budget,
        ))
        galleries.extend(extra)
    except Exception as browser_error:
        if api_error is not None:
            raise RuntimeError(f"dy-cli 关键词搜索被风控拦截且浏览器恢复失败: {browser_error}") from api_error
        # Native page-one results remain usable; a blocked recovery must not
        # discard them.
        print(f"dy-cli browser search recovery failed, keeping native results: {browser_error}", file=sys.stderr)
    if api_error is not None and not galleries:
        # The recovery ran but returned nothing (captcha unsolved, login wall).
        # Preserve the risk-control context instead of a misleading "no
        # candidates" message.
        raise RuntimeError(
            "dy-cli 关键词搜索未取得结果（平台风控拦截），浏览器恢复也未取得结果；"
            "官方搜索能力可能已被服务端调整。请稍后重试，"
            "或在页面“平台登录”中重新扫码登录后重试。"
        ) from api_error
    return galleries


def _creator_identity(client: Any, request: CreatorFetchRequest) -> Any:
    return douyin_identity(
        client, request.profile_url or request.creator_id or request.creator_name,
        nickname=bool(request.creator_name), known_sec_uid=request.known_creator_id,
    )


def _fetch_creator(client: Any, request: CreatorFetchRequest, identity: Any = None) -> dict[str, Any]:
    identity = identity or _creator_identity(client, request)
    collector = CreatorCollector(identity, request)
    while True:
        try:
            payload = client.get_user_posts(identity.canonical_id, max_cursor=int(collector.native), count=20)
            rows = payload.get("aweme_list")
            if not isinstance(rows, list):
                raise ValueError("creator timeline did not contain aweme_list; check account access")
            if not collector.consume(rows, payload.get("max_cursor"), bool(payload.get("has_more"))):
                break
            time.sleep(max(0.1, float(os.getenv("DOUYIN_CREATOR_SLEEP_SECONDS", "0.25"))))
        except Exception as exc:
            if not collector.pages_fetched:
                raise
            collector.warnings.append(str(exc))
            break
    return collector.result()


def _looks_like_douyin_creator_url(url: str) -> bool:
    """Return true for explicit Douyin profile/share URLs.

    ``v.douyin.com`` is also used for作品 shares, so short links are only
    treated as creator links after ``resolve_share_url`` has identified them
    as a homepage. Full ``/user`` and ``/share/user`` links are unambiguous.
    """
    parsed = urlparse(url)
    if (parsed.hostname or "").lower() not in {"douyin.com", "www.douyin.com", "v.douyin.com"}:
        return False
    path = parsed.path.rstrip("/").lower()
    return path.startswith("/user/") or path.startswith("/share/user/")


def _creator_items_from_profile_share(client: Any, url: str, limit: int, account: str | None = None, *, search_request: SearchRequest | None = None) -> list[dict[str, Any]]:
    """Resolve a homepage share while preserving the requested media types."""
    resolver = getattr(client, "resolve_creator_share_url", None)
    if not callable(resolver):
        raise RuntimeError("当前 dy-cli 不支持抖音主页短链接解析，请更新桌面应用后重试")
    profile_url = str(resolver(url))
    request = CreatorFetchRequest(
        platform="douyin",
        profile_url=profile_url,
        max_posts=search_request.max_posts if search_request else max(20, min(100, max(1, limit))),
        max_images=(search_request.image_limit or min(200, search_request.max_results)) if search_request else max(1, min(200, limit)),
        max_videos=search_request.video_limit if search_request else None,
        per_post_limit=search_request.per_post_limit if search_request else None,
        media_type=search_request.media_type if search_request else "images",
        include_video_covers=(search_request.media_type == "images") if search_request else True,
        download=False,
    )
    result = _fetch_creator_with_fallback(client, request, account)
    items = [item for item in result.get("items", []) if isinstance(item, dict)]
    # The source normalizer and service apply separate image/video quotas.
    # Slicing this gallery first can remove every later video in the account.
    return items if search_request else items[: max(1, limit)]


def _browser_storage_state(account: str | None = None) -> Path | None:
    """Locate the Playwright storage state produced by dy-cli login."""
    path = session_path("douyin", ROOT, account)
    return path if path.is_file() else None


def _browser_endpoint(url: str) -> str:
    path = urlparse(url).path
    if path.endswith("/user/profile/other/"):
        return "profile"
    if path.endswith("/aweme/post/"):
        return "posts"
    if path.endswith("/discover/search/"):
        return "user_search"
    return ""


def _browser_profile(payload: Any) -> dict[str, Any] | None:
    """Extract a user object from profile or user-search JSON responses."""
    if not isinstance(payload, dict):
        return None
    direct = payload.get("user")
    if isinstance(direct, dict) and direct.get("sec_uid"):
        return direct
    for key in ("user_info", "user_info_list", "user_list", "users", "data", "result"):
        child = payload.get(key)
        if isinstance(child, dict):
            if child.get("sec_uid"):
                return child
            if profile := _browser_profile(child):
                return profile
        elif isinstance(child, list):
            for row in child:
                if isinstance(row, dict):
                    candidate = row.get("user_info") if isinstance(row.get("user_info"), dict) else row
                    if isinstance(candidate, dict) and candidate.get("sec_uid"):
                        return candidate
                    if profile := _browser_profile(row):
                        return profile
    return None


def _browser_user_matches(payload: Any, requested: str, nickname: bool = False) -> list[dict[str, Any]]:
    """Return exact account-ID matches from a browser user-search response."""
    matches: dict[str, dict[str, Any]] = {}

    def walk(value: Any) -> None:
        if isinstance(value, dict):
            sec_uid = str(value.get("sec_uid") or value.get("secUid") or "")
            keys = ("nickname", "nick_name", "display_name") if nickname else ("unique_id", "short_id", "uid")
            if sec_uid and any(str(value.get(key) or "") == requested for key in keys):
                matches[sec_uid] = value
            for child in value.values():
                walk(child)
        elif isinstance(value, list):
            for child in value:
                walk(child)

    walk(payload)
    return list(matches.values())


def _browser_post_cursor(url: str, payload: dict[str, Any]) -> tuple[str, bool, str]:
    """Read pagination values while tolerating minor endpoint shape changes."""
    query = parse_qs(urlparse(url).query)
    requested = str((query.get("max_cursor") or [""])[0])
    native = payload.get("max_cursor")
    if native in (None, ""):
        native = payload.get("maxCursor")
    has_more = payload.get("has_more")
    if has_more is None:
        has_more = payload.get("hasMore")
    if isinstance(has_more, str):
        has_more = has_more.strip().lower() in {"1", "true", "yes"}
    else:
        has_more = bool(has_more)
    return str(native if native is not None else ""), has_more, requested


def _browser_items_from_payload(
    payload: dict[str, Any],
    identity: Any,
    request: CreatorFetchRequest,
    collector: CreatorCollector,
    response_url: str = "",
) -> bool:
    """Consume one captured post response; return whether it was a valid page."""
    rows = payload.get("aweme_list") or payload.get("awemeList")
    if not isinstance(rows, list):
        return False
    next_native, has_more, requested_cursor = _browser_post_cursor(response_url, payload)
    # On resume, ignore the initial page until the browser asks for the saved
    # native cursor. This preserves CreatorCollector's offset semantics.
    if collector.native != "0" and requested_cursor and requested_cursor != collector.native:
        return False
    return collector.consume(rows, next_native, has_more)


async def _fetch_creator_via_browser(request: CreatorFetchRequest, account: str | None = None) -> dict[str, Any]:
    """Collect Douyin creator responses inside a real logged-in browser.

    The browser is responsible for dynamic webid/msToken/a-bogus/security
    headers. We only observe the public JSON responses emitted by the profile
    page and never attempt to bypass a challenge or login wall.
    """
    try:
        from playwright.async_api import async_playwright
    except ModuleNotFoundError as exc:
        if exc.name not in {"playwright", "playwright.async_api"}:
            raise
        raise RuntimeError(
            "浏览器采集依赖 Playwright 未安装；桌面版请重新运行 安装桌面版.bat。"
            "命令行环境请在当前 Python 环境安装 playwright，"
            "再执行 python -m playwright install chromium。"
        ) from exc

    requested = request.profile_url or request.creator_id or request.creator_name or ""
    target = requested
    if target.startswith(("http://", "https://")):
        target = target.rstrip("/").rsplit("/", 1)[-1]
    target = target.removeprefix("douyin-user:").removeprefix("douyin-user：")
    storage_state = _browser_storage_state(account)
    timeout_ms = max(10_000, int(os.getenv("DOUYIN_BROWSER_TIMEOUT_MS", os.getenv("BROWSER_TIMEOUT_MS", "30000"))))
    headless = os.getenv("DOUYIN_BROWSER_HEADLESS", os.getenv("BROWSER_HEADLESS", "true")).lower() in {"1", "true", "yes"}
    executable = os.getenv("DOUYIN_BROWSER_PATH") or os.getenv("MEDIA_CRAWLER_BROWSER_PATH")

    launch_options: dict[str, Any] = {"headless": headless}
    if executable and Path(executable).is_file():
        launch_options["executable_path"] = executable
    elif os.getenv("DOUYIN_BROWSER_CHANNEL") or os.getenv("BROWSER_CHANNEL"):
        launch_options["channel"] = os.getenv("DOUYIN_BROWSER_CHANNEL") or os.getenv("BROWSER_CHANNEL")

    async with async_playwright() as playwright:
        browser = await _launch_browser(playwright, launch_options)
        context_options: dict[str, Any] = {"viewport": {"width": 1440, "height": 1000}}
        if storage_state:
            context_options["storage_state"] = str(storage_state)
        context = await browser.new_context(**context_options)
        page = await context.new_page()
        captured: list[tuple[str, dict[str, Any]]] = []
        capture_tasks: set[asyncio.Task[Any]] = set()

        async def capture(response: Any) -> None:
            endpoint = _browser_endpoint(response.url)
            if not endpoint:
                return
            try:
                # Decode the completed response body in the task rather than
                # calling response.json() directly from the event callback.
                body = await response.body()
                payload = json.loads(body.decode("utf-8", errors="replace"))
            except Exception:
                return
            if isinstance(payload, dict):
                captured.append((response.url, payload))

        def schedule_capture(response: Any) -> None:
            task = asyncio.create_task(capture(response))
            capture_tasks.add(task)
            task.add_done_callback(capture_tasks.discard)

        page.on("response", schedule_capture)
        try:
            # A handle URL is accepted by the web app in most regions. If it
            # does not emit a profile response, the exact user-search route is
            # used below to resolve it without guessing among similar names.
            profile_url = f"https://www.douyin.com/user/{quote(target, safe='') }"
            await page.goto(profile_url, wait_until="domcontentloaded", timeout=timeout_ms)

            identity_data: dict[str, Any] | None = None
            deadline = time.monotonic() + min(timeout_ms / 1000, 12)
            while time.monotonic() < deadline and not identity_data:
                for response_url, payload in captured:
                    if _browser_endpoint(response_url) == "profile":
                        candidate = _browser_profile(payload)
                        if candidate and candidate.get("sec_uid"):
                            identity_data = candidate
                            break
                if identity_data:
                    break
                await page.wait_for_timeout(max(100, int(os.getenv("DOUYIN_BROWSER_POLL_MS", "400"))))

            # A canonical sec_uid came from the signed API identity lookup or
            # from the resolved profile URL. Recent Douyin web responses may
            # omit the profile object entirely (or return it in a shape that
            # no longer exposes sec_uid), but the account identifier remains
            # authoritative. Continue with that ID so the post timeline can
            # still be captured instead of failing during identity discovery.
            if not identity_data and target.startswith("MS4w"):
                identity_data = {"sec_uid": target, "nickname": ""}

            if not identity_data and not target.startswith("MS4w"):
                captured.clear()
                search_url = f"https://www.douyin.com/search/{quote(target, safe='')}?type=user"
                await page.goto(search_url, wait_until="domcontentloaded", timeout=timeout_ms)
                deadline = time.monotonic() + min(timeout_ms / 1000, 12)
                while time.monotonic() < deadline:
                    matches: list[dict[str, Any]] = []
                    for response_url, payload in captured:
                        if _browser_endpoint(response_url) == "user_search":
                            matches.extend(_browser_user_matches(payload, target, nickname=bool(request.creator_name)))
                    unique = {str(row.get("sec_uid")): row for row in matches if row.get("sec_uid")}
                    if unique:
                        # User-search results are relevance ordered. The
                        # timeline collector below still validates every post
                        # against this sec_uid before accepting any media.
                        identity_data = next(iter(unique.values()))
                        break
                    await page.wait_for_timeout(max(100, int(os.getenv("DOUYIN_BROWSER_POLL_MS", "400"))))
                if not identity_data:
                    kind = "nickname" if request.creator_name else "account ID"
                    raise RuntimeError(f"creator_identity_unresolved: browser user search did not return one exact {kind}")
                captured.clear()
                await page.goto(f"https://www.douyin.com/user/{quote(str(identity_data['sec_uid']), safe='')}", wait_until="domcontentloaded", timeout=timeout_ms)

            if not identity_data or not identity_data.get("sec_uid"):
                raise RuntimeError("creator_identity_unresolved: browser profile did not expose sec_uid")
            canonical = str(identity_data["sec_uid"])
            if target.startswith("MS4w") and canonical != target:
                raise RuntimeError("creator_identity_mismatch: browser profile sec_uid differs from requested ID")
            if not target.startswith("MS4w"):
                keys = ("nickname", "nick_name", "display_name") if request.creator_name else ("unique_id", "short_id", "uid")
                if not any(str(identity_data.get(key) or "") == target for key in keys):
                    raise RuntimeError("creator_identity_mismatch: browser profile account identity differs from requested value")

            from social_image_mcp.models import CreatorIdentity, Platform

            identity = CreatorIdentity(
                platform=Platform.DOUYIN,
                requested_id=requested,
                canonical_id=canonical,
                name=str((identity_data or {}).get("nickname") or ""),
                profile_url=f"https://www.douyin.com/user/{canonical}",
                source="dy-cli-browser",
                matched_by="sec_uid" if target.startswith("MS4w") else ("exact_account_name" if request.creator_name else "exact_account_id"),
            )
            collector = CreatorCollector(identity, request)
            consumed: set[tuple[str, str]] = set()
            page_limit = min(100, max(10, (request.max_posts + 9) // 10 + 5))
            for _ in range(page_limit):
                await page.wait_for_timeout(max(150, int(os.getenv("DOUYIN_BROWSER_POLL_MS", "400"))))
                progressed = False
                for response_url, payload in list(captured):
                    if _browser_endpoint(response_url) != "posts":
                        continue
                    rows = payload.get("aweme_list") or payload.get("awemeList") or []
                    first_id = str(rows[0].get("aweme_id") or "") if rows and isinstance(rows[0], dict) else ""
                    next_native, has_more, requested_cursor = _browser_post_cursor(response_url, payload)
                    key = (requested_cursor or "0", first_id)
                    if key in consumed:
                        continue
                    consumed.add(key)
                    if _browser_items_from_payload(payload, identity, request, collector, response_url):
                        progressed = True
                    if collector.posts_fetched >= request.max_posts or collector.pages_fetched >= page_limit:
                        break
                    if not has_more and collector.pages_fetched:
                        break
                if collector.posts_fetched >= request.max_posts or (collector.pages_fetched and collector.next_cursor is None):
                    break
                # The profile uses infinite scroll to request the next cursor.
                await page.evaluate("window.scrollTo(0, document.body.scrollHeight)")
                if not progressed and not captured:
                    await page.wait_for_timeout(max(150, int(os.getenv("DOUYIN_BROWSER_POLL_MS", "400"))))
            if not collector.pages_fetched:
                raise RuntimeError("creator_source_error: browser profile did not return an aweme_list response")
            return collector.result()
        finally:
            if capture_tasks:
                await asyncio.gather(*capture_tasks, return_exceptions=True)
            await context.close()
            await browser.close()


def _browser_fallback_enabled() -> bool:
    """Douyin's signed post API is risk-controlled per account/network, so the
    native route can 403 even with a valid cookie. Browser capture generates
    fresh signatures inside a real page and recovers those runs, so fallback
    is automatic unless it is explicitly disabled."""
    return os.getenv("DOUYIN_BROWSER_FALLBACK", "auto").strip().lower() not in {
        "0", "false", "no", "off", "never", "native",
    }


def _fetch_creator_with_fallback(client: Any, request: CreatorFetchRequest, account: str | None = None) -> dict[str, Any]:
    """Use dy-cli's native API route first, then browser capture when it is blocked."""
    http_error: Exception | None = None
    identity = None
    try:
        identity = _creator_identity(client, request)
        return _fetch_creator(client, request, identity)
    except Exception as exc:
        http_error = exc

    if not _browser_fallback_enabled():
        raise RuntimeError(f"dy-cli native creator route failed: {http_error}") from http_error

    if identity is not None:
        # The account is settled: the browser only has to reach its timeline.
        # Repeating a nickname lookup there means the user-search page, which
        # headless mode cannot pass, and hides the real failure (the timeline).
        request = request.model_copy(update={
            "profile_url": identity.profile_url, "creator_name": None, "creator_id": None,
        })
    try:
        result = asyncio.get_event_loop().run_until_complete(_fetch_creator_via_browser(request, account))
        if http_error and result.get("warnings") is None:
            # Keep the successful response clean; the source identity already
            # records that browser capture was used. Do not turn recovery into
            # a partial creator job merely because the first route was blocked.
            result["warnings"] = []
        return result
    except Exception as browser_error:
        raise RuntimeError(f"dy-cli creator routes failed: http={http_error}; browser={browser_error}") from browser_error


def _sync_fetch(args: argparse.Namespace) -> list[dict[str, Any]] | dict[str, Any]:
    _configure_browser_runtime()
    from dy_cli.engines.api_client import DouyinAPIClient, DouyinAPIError
    from dy_cli.utils.signature import close_sign_page

    # dy-cli's synchronous client signs requests through Playwright. Keep one
    # event loop alive for the whole worker call so the signature page is
    # created and closed on the same loop instead of becoming a leaked task.
    loop = asyncio.new_event_loop()
    asyncio.set_event_loop(loop)
    client = DouyinAPIClient.from_config(args.account)
    saved_cookie = cookie_header("douyin", read_session("douyin", ROOT, args.account), "https://www.douyin.com/")
    if saved_cookie:
        client.cookie = saved_cookie
    try:
        if creator_json := os.getenv("SOCIAL_IMAGE_CREATOR_REQUEST"):
            request = CreatorFetchRequest.model_validate_json(creator_json)
            if request.platform.value != "douyin":
                raise ValueError("dy-cli creator platform must be douyin")
            if not client.cookie:
                raise RuntimeError("dy-cli login is required for creator retrieval")
            return _fetch_creator_with_fallback(client, request, args.account)
        search_json = os.getenv("SOCIAL_IMAGE_SEARCH_REQUEST")
        search_request = SearchRequest.model_validate_json(search_json) if search_json else None
        if args.health_check:
            if not client.cookie:
                raise RuntimeError("dy-cli 未检测到抖音登录态，请先运行 scripts\\douyin_login.ps1 完成一次扫码登录")
            payload = client.search("测试", search_type="general", count=1)
            nil_info = payload.get("search_nil_info") if isinstance(payload, dict) else None
            if isinstance(nil_info, dict) and nil_info.get("search_nil_type") == "verify_check":
                raise RuntimeError("抖音返回 verify_check，当前网络或账号需要人工验证")
            if isinstance(payload, dict) and payload.get("status_code", 0) not in (0, None):
                raise RuntimeError(f"抖音健康检查失败: {payload.get('status_msg') or payload.get('status_code')}")
            return {"ok": True, "cookie": True, "source": "dy-cli", "candidates": len(_records(payload))}
        media_type = search_request.media_type if search_request else "images"
        profile_share_url: str | None = None
        if args.url:
            # A homepage share is intentionally not accepted by
            # ``resolve_share_url`` (that method is for one作品). Remember
            # this case and route it through the creator collector below.
            try:
                client.resolve_share_url(args.url)
            except Exception:
                if _looks_like_douyin_creator_url(args.url):
                    profile_share_url = args.url
                else:
                    # Short homepage links do not have a stable path. Let the
                    # dedicated resolver confirm them instead of relying on
                    # the wording of the作品 resolver's exception.
                    try:
                        client.resolve_creator_share_url(args.url)
                    except Exception:
                        pass
                    else:
                        profile_share_url = args.url

        if args.item_id or args.url:
            # A recent exact result is safe to reuse even if the login cookie
            # has temporarily expired; no new platform request is made.
            cached_id = args.item_id
            if not cached_id and args.url:
                try:
                    cached_id = client.resolve_share_url(args.url)
                except Exception:
                    cached_id = None
            if cached_id and (cached := _load_cached_items(cached_id, media_type=media_type)) and len(cached) >= max(1, args.limit):
                # The service applies the user's final media limit. Keep the
                # complete cached gallery here so an exact post can be
                # traversed without silently dropping later frames.
                return cached

        if not client.cookie:
            raise RuntimeError("dy-cli 未检测到抖音登录态，请先运行 scripts\\douyin_login.ps1 完成一次扫码登录")

        if profile_share_url:
            return _creator_items_from_profile_share(client, profile_share_url, args.limit, args.account, search_request=search_request)

        if args.item_id or args.url:
            item_id = args.item_id or client.resolve_share_url(args.url)
            return _resolve_item_gallery(client, item_id, media_type) or []

        if not args.query.strip():
            raise RuntimeError("关键词不能为空；请传入 --query 或 --item-id/--url")
        # The dedicated atlas/video endpoints can be empty or challenged while
        # the general endpoint still works (and vice versa). Keep each media
        # type on its own bounded fallback sequence.
        started = time.monotonic()
        galleries = _search_with_recovery(
            client, args.query, media_type, args.limit,
            max_posts=search_request.max_posts if search_request else args.limit,
            account=args.account,
            seconds_left=started + _source_timeout_seconds() - time.monotonic(),
        )

        # Round-robin preserves post diversity before adding extra frames from
        # large galleries, giving the reranker meaningfully different choices.
        result: list[dict[str, Any]] = []
        image_index = 0
        while len(result) < args.limit:
            added = False
            for gallery in galleries:
                if image_index < len(gallery):
                    result.append(gallery[image_index])
                    added = True
                    if len(result) >= args.limit:
                        break
            if not added:
                break
            image_index += 1
        result = result[: max(1, args.limit)]
        _save_cached_items(result, media_type=media_type)
        return result
    except DouyinAPIError as exc:
        raise RuntimeError(f"dy-cli 抖音请求失败: {exc}") from exc
    finally:
        client.close()
        try:
            loop.run_until_complete(close_sign_page())
            # Playwright closes its Windows subprocess transports on the next
            # event-loop turn. Let that cleanup finish before closing the loop.
            loop.run_until_complete(asyncio.sleep(0.05))
            loop.run_until_complete(loop.shutdown_asyncgens())
        except Exception:
            pass
        asyncio.set_event_loop(None)
        loop.close()


def main() -> int:
    _configure_stdio()
    args = _parser().parse_args()
    try:
        # _sync_fetch owns one event loop for dy-cli's signer. Running it in
        # the process main thread lets Playwright close all Windows transports
        # before interpreter shutdown.
        result = _sync_fetch(args)
    except Exception as exc:
        print(f"dy-cli bridge failed: {exc}", file=sys.stderr)
        return 2
    if emit_bridge_result(result):
        return 0
    if isinstance(result, dict):
        print(json.dumps(result, ensure_ascii=False, separators=(",", ":")))
        return 0
    if not result:
        media_type = "images"
        try:
            request_payload = json.loads(os.getenv("SOCIAL_IMAGE_SEARCH_REQUEST") or "{}")
            if request_payload.get("media_type") in {"images", "videos", "all"}:
                media_type = request_payload["media_type"]
        except (json.JSONDecodeError, AttributeError):
            pass
        print(json.dumps({"source_status": "empty", "media_type": media_type}, ensure_ascii=False, separators=(",", ":")))
        return 0
    for item in result:
        print(json.dumps(item, ensure_ascii=False, separators=(",", ":")))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
