import asyncio
import json
from pathlib import Path
from types import SimpleNamespace

import pytest

from scripts import work_picker
from scripts.work_picker import WorkPicker, account_folder, saved_pictures

POST = "7716440149055407615"
OTHER = "7695073527029136305"


def _gallery(count=4):
    return [{"id": f"{POST}:{number}", "platform": "douyin", "media_type": "image", "post_id": POST,
             "media_index": number, "image_url": f"https://cdn.test/{number}.jpg", "title": "作品"}
            for number in range(1, count + 1)]


def _folder(tmp_path, name="公子姓張"):
    folder = tmp_path / "downloads" / "douyin" / name
    (folder / "images").mkdir(parents=True)
    return folder


def _saved(folder, number, creator="MS4wLjABAAAAxyz", post=POST, **overrides):
    """A picture as the downloader leaves it: a file and a line in the manifest."""
    path = folder / "images" / f"20261207_060847_{post}_作品{'' if number == 1 else f'_{number:02d}'}.jpg"
    path.write_bytes(b"image" if number != 2 else b"other image")
    record = {"candidate_id": f"{post}:{number}", "platform": "douyin", "media_type": "image",
              "image_url": f"https://cdn.test/{number}.jpg?sign=x", "path": str(path), "sha256": f"sha{number}",
              "post_id": post, "media_index": number, "creator_id": creator, "status": "downloaded"}
    record.update(overrides)
    with (folder / "manifest.jsonl").open("a", encoding="utf-8") as handle:
        handle.write(json.dumps(record, ensure_ascii=False) + "\n")
    return path


def _picker(tmp_path, folder, *, download=None):
    async def fake_download(items, target):
        records = []
        for item in items:
            path = target / "images" / f"20261207_060847_{POST}_作品_{item['media_index']:02d}.jpg"
            path.write_bytes(b"new image")
            records.append(SimpleNamespace(status="downloaded", path=str(path), error=None))
            with (target / "manifest.jsonl").open("a", encoding="utf-8") as handle:
                handle.write(json.dumps({"platform": "douyin", "media_type": "image", "post_id": POST,
                                         "media_index": item["media_index"], "path": str(path),
                                         "creator_id": item.get("creator_id") or "", "status": "downloaded"}) + "\n")
        return records

    async def fake_gallery(post_id):
        assert post_id == POST
        return _gallery()

    return WorkPicker(tmp_path / "downloads", gallery=fake_gallery, download=download or fake_download)


def test_folder_counts_only_inside_downloads(tmp_path):
    folder = _folder(tmp_path)
    root = tmp_path / "downloads"
    assert account_folder(str(folder), root) == folder
    _folder(tmp_path, "另一个账号")
    for value in (str(tmp_path), str(tmp_path / "downloads"), str(tmp_path / "elsewhere"),
                  str(tmp_path / "downloads" / "douyin" / ".." / ".." / "outside"), str(folder / ".." / "不存在"), ""):
        with pytest.raises(ValueError):
            account_folder(value, root)


def test_saved_pictures_are_the_files_still_there(tmp_path):
    folder = _folder(tmp_path)
    _saved(folder, 1)
    deleted = _saved(folder, 2)
    _saved(folder, 3, post=OTHER)
    _saved(folder, 4, status="failed")
    # The next collection recorded the same first picture as already there.
    _saved(folder, 1, status="existing")
    deleted.unlink()

    assert sorted(saved_pictures(folder, POST)) == [1]
    assert saved_pictures(folder, POST)[1]["creator_id"] == "MS4wLjABAAAAxyz"


def test_a_copied_manifests_lines_about_the_original_folder_do_not_count(tmp_path, monkeypatch):
    folder = _folder(tmp_path)
    _saved(folder, 1)
    elsewhere = tmp_path / "original"
    elsewhere.mkdir()
    stray = elsewhere / "not this folder.jpg"
    stray.write_bytes(b"image")
    with (folder / "manifest.jsonl").open("a", encoding="utf-8") as handle:
        handle.write(json.dumps({"platform": "douyin", "media_type": "image", "post_id": POST,
                                 "media_index": 2, "path": str(stray), "image_url": "https://cdn.test/2.jpg",
                                 "creator_id": "MS4wLjABAAAAxyz", "status": "downloaded"}) + "\n")

    listed = asyncio.run(_picker(tmp_path, folder).images({"post_id": POST, "folder": str(folder)}))
    assert [row["saved"] is not None for row in listed["items"]] == [True, False, False, False]

    recycled = []
    monkeypatch.setattr(work_picker, "_recycle", lambda path: (recycled.append(path), path.unlink()))
    result = asyncio.run(_picker(tmp_path, folder).select({"post_id": POST, "folder": str(folder), "keep": [1]}))

    assert result["removed"] == 0 and recycled == [] and stray.exists()


def test_a_picture_asked_for_again_comes_from_its_recorded_address(tmp_path):
    folder = _folder(tmp_path)
    _saved(folder, 1)
    gone = _saved(folder, 2)
    gone.unlink()  # deleted by hand: the file is gone, the manifest line stays
    asked = []
    real = _picker(tmp_path, folder)

    async def download(items, target):
        asked.extend(items)
        return await real._download(items, target)

    picker = WorkPicker(tmp_path / "downloads", gallery=real._gallery, download=download)
    result = asyncio.run(picker.select({"post_id": POST, "folder": str(folder), "keep": [1, 2]}))

    assert [item["media_index"] for item in asked] == [2]
    # The address the collection used, not the smaller copy the work link hands out.
    assert asked[0]["image_url"] == "https://cdn.test/2.jpg?sign=x"
    assert result["added"] == 1
    assert [row["saved"] is not None for row in result["items"]] == [True, True, False, False]


def test_listing_marks_what_is_saved_and_what_is_not(tmp_path):
    folder = _folder(tmp_path)
    first = _saved(folder, 1)
    picker = _picker(tmp_path, folder)
    listed = asyncio.run(picker.images({"post_id": POST, "folder": str(folder)}))

    assert listed["ok"] is True
    assert [(row["media_index"], row["saved"]) for row in listed["items"]] == [
        (1, str(first)), (2, None), (3, None), (4, None)]


def test_keeping_the_saved_ones_and_adding_one_downloads_only_the_new_one(tmp_path, monkeypatch):
    folder = _folder(tmp_path)
    _saved(folder, 1)
    _saved(folder, 2)
    asked = []
    real = _picker(tmp_path, folder)

    async def download(items, target):
        asked.extend(items)
        return await real._download(items, target)

    picker = WorkPicker(tmp_path / "downloads", gallery=real._gallery, download=download)
    result = asyncio.run(picker.select({"post_id": POST, "folder": str(folder), "keep": [1, 2, 3]}))

    assert [item["media_index"] for item in asked] == [3]
    # The new file is filed under the account the folder belongs to.
    assert asked[0]["creator_id"] == "MS4wLjABAAAAxyz"
    assert result["removed"] == 0 and result["added"] == 1 and result["failed"] == 0
    assert [row["saved"] is not None for row in result["items"]] == [True, True, True, False]


def test_unticking_a_saved_picture_recycles_it_and_the_choice_can_be_reversed(tmp_path, monkeypatch):
    folder = _folder(tmp_path)
    first = _saved(folder, 1)
    second = _saved(folder, 2)
    recycled = []
    monkeypatch.setattr(work_picker, "_recycle", lambda path: (recycled.append(path), path.unlink()))
    picker = _picker(tmp_path, folder)
    body = {"post_id": POST, "folder": str(folder)}

    asyncio.run(picker.select(dict(body, keep=[1])))

    assert recycled == [second] and not second.exists() and first.exists()
    # The download list no longer shows the file that is gone.
    assert "_02.jpg" not in (folder / "公子姓張.md").read_text(encoding="utf-8")
    # Asking for it again brings it back: a picture taken off on request is no
    # longer one the next collection must keep out.
    result = asyncio.run(picker.select(dict(body, keep=[1, 2])))

    assert result["added"] == 1 and result["removed"] == 0
    assert [row["saved"] is not None for row in result["items"]] == [True, True, False, False]
    records = [json.loads(line) for line in (folder / "manifest.jsonl").read_text(encoding="utf-8").splitlines()]
    assert sum(record.get("media_index") == 2 and record.get("status") == "downloaded" for record in records) == 1


def test_unticking_everything_removes_the_works_files(tmp_path, monkeypatch):
    folder = _folder(tmp_path)
    paths = [_saved(folder, number) for number in (1, 2)]
    monkeypatch.setattr(work_picker, "_recycle", lambda path: path.unlink())
    picker = _picker(tmp_path, folder)

    result = asyncio.run(picker.select({"post_id": POST, "folder": str(folder), "keep": []}))

    assert result["removed"] == 2 and not any(path.exists() for path in paths)
    assert all(row["saved"] is None for row in result["items"])


def test_a_failed_download_is_reported_and_nothing_else_changes(tmp_path):
    folder = _folder(tmp_path)
    _saved(folder, 1)

    async def failing(items, target):
        return [SimpleNamespace(status="failed", path=None, error="HTTP 403") for _ in items]

    picker = _picker(tmp_path, folder, download=failing)
    result = asyncio.run(picker.select({"post_id": POST, "folder": str(folder), "keep": [1, 3]}))

    assert result["added"] == 0 and result["failed"] == 1 and result["errors"] == ["HTTP 403"]
    assert [row["saved"] is not None for row in result["items"]] == [True, False, False, False]


@pytest.mark.parametrize("body", [
    {"post_id": "abc", "folder": "x", "keep": [1]},
    {"post_id": POST, "folder": "x", "keep": "12"},
    {"post_id": POST, "folder": "x", "keep": [True]},
    {"post_id": POST, "folder": "x", "keep": [99]},
    {"post_id": POST, "folder": "x"},
])
def test_requests_that_do_not_make_sense_are_refused_before_anything_changes(tmp_path, body):
    folder = _folder(tmp_path)
    _saved(folder, 1)
    body["folder"] = str(folder)
    with pytest.raises(ValueError):
        asyncio.run(_picker(tmp_path, folder).select(body))
    assert list((folder / "images").iterdir()) and len(list((folder / "images").iterdir())) == 1


def test_a_gallery_the_platform_did_not_return_is_an_error(tmp_path):
    folder = _folder(tmp_path)

    async def empty(post_id):
        return []

    async def failing(post_id):
        raise RuntimeError("没有取到这个作品的图片：dy-cli 抖音请求失败")

    for gallery in (empty, failing):
        picker = WorkPicker(tmp_path / "downloads", gallery=gallery)
        with pytest.raises(RuntimeError, match="没有取到这个作品的图片"):
            asyncio.run(picker.images({"post_id": POST, "folder": str(folder)}))
    assert list((folder / "images").iterdir()) == []
