"""Choose which pictures of one collected Douyin work to keep.

A photo post often holds more pictures than the collection saved (the
per-work limit), and some of the saved ones are not wanted. The page lists
every picture of the work; this module says which of them are in the folder
and applies the user's choice to that folder and nowhere else.
"""
from __future__ import annotations

import json
import os
import re
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT / "src") not in sys.path:
    sys.path.insert(0, str(ROOT / "src"))

# A gallery is remembered for the page to choose from; its signed addresses
# outlive that by far, and a stale list must not be applied after a break.
GALLERY_TTL_SECONDS = 30 * 60
SAVED = {"downloaded", "existing"}
MAX_KEEP = 200


def work_id(value: object) -> str:
    text = str(value or "").strip()
    if not re.fullmatch(r"\d{10,25}", text):
        raise ValueError("作品号无效，无法读取这个作品的图片。")
    return text


def account_folder(value: object, downloads_root: Path) -> Path:
    """The folder a finished collection used.

    The page names it (it knows where the files went); it counts only when it
    is an existing folder inside the downloads folder, so nothing outside the
    user's downloads can be changed or removed through it.
    """
    root = Path(downloads_root).resolve()
    try:
        folder = Path(str(value or "")).resolve()
    except (OSError, ValueError, TypeError):
        raise ValueError("没有找到这个作品的保存文件夹。") from None
    if folder == root or not folder.is_relative_to(root) or not folder.is_dir():
        raise ValueError("没有找到这个作品的保存文件夹。")
    return folder


def _is_picture_of(record: object, post_id: str) -> bool:
    return (
        isinstance(record, dict)
        and record.get("platform") == "douyin"
        and record.get("media_type", "image") == "image"
        and str(record.get("post_id") or "") == post_id
    )


def saved_pictures(folder: Path, post_id: str) -> dict[int, dict]:
    """The work's pictures that are in the folder now, by their number in the work.

    The download manifest is the record of what was saved; a picture whose
    file is gone was deleted on purpose and does not count. A manifest that
    arrived with a copied folder still names the original folder, so a line
    only counts while it points inside this folder.
    """
    folder = Path(folder).resolve()
    saved: dict[int, dict] = {}
    try:
        lines = (folder / "manifest.jsonl").read_text(encoding="utf-8").splitlines()
    except OSError:
        return saved
    for line in lines:
        try:
            record = json.loads(line)
        except ValueError:
            continue
        if not _is_picture_of(record, post_id) or record.get("status") not in SAVED:
            continue
        path = Path(str(record.get("path") or ""))
        try:
            inside = path.resolve().is_relative_to(folder)
        except (OSError, ValueError):
            inside = False
        if inside and path.is_file():
            saved[int(record.get("media_index") or 1)] = {
                "path": str(path), "creator_id": str(record.get("creator_id") or ""),
            }
    return saved


def recorded_addresses(folder: Path, post_id: str) -> dict[int, str]:
    """The address each of the work's pictures was downloaded from, where the manifest says.

    That address still serves the file the collection saved, so asking it
    again brings the same picture back; the work's own list only offers a
    smaller copy.
    """
    addresses: dict[int, str] = {}
    try:
        lines = (folder / "manifest.jsonl").read_text(encoding="utf-8").splitlines()
    except OSError:
        return addresses
    for line in lines:
        try:
            record = json.loads(line)
        except ValueError:
            continue
        if not _is_picture_of(record, post_id):
            continue
        url = str(record.get("image_url") or "")
        if url:
            addresses[int(record.get("media_index") or 1)] = url
    return addresses


def describe(pictures: list[dict], saved: dict[int, dict]) -> list[dict]:
    """What the page shows: every picture, with the file it has, if any."""
    rows = []
    for position, item in enumerate(pictures, start=1):
        index = int(item.get("media_index") or 0) or position
        record = saved.get(index) or {}
        rows.append({
            "media_index": index, "image_url": str(item.get("image_url") or ""),
            "permalink": str(item.get("permalink") or ""),
            "saved": record.get("path"),
        })
    return rows


def forget_pictures(folder: Path, post_id: str, indexes: set[int]) -> int:
    """Take pictures off the download manifest so they can be downloaded again.

    A deleted picture stays on record as downloaded, which is what keeps the
    next collection from bringing it back. A picture the user has now asked
    for is no longer that case.
    """
    manifest = folder / "manifest.jsonl"
    try:
        lines = manifest.read_text(encoding="utf-8").splitlines()
    except OSError:
        return 0
    kept, forgotten = [], 0
    for line in lines:
        try:
            record = json.loads(line)
        except ValueError:
            record = None
        if _is_picture_of(record, post_id) and int(record.get("media_index") or 1) in indexes:
            forgotten += 1
            continue
        kept.append(line)
    if forgotten:
        temporary = manifest.with_suffix(manifest.suffix + ".tmp")
        temporary.write_text("\n".join(kept) + ("\n" if kept else ""), encoding="utf-8")
        os.replace(temporary, manifest)
    return forgotten


def rewrite_index(folder: Path) -> None:
    """Bring the folder's download list in line with the files that are in it."""
    from social_image_mcp.models import Platform
    from social_image_mcp.storage import StorageAgent

    StorageAgent(folder).write_index(folder, Platform.DOUYIN)


def _recycle(path: Path) -> None:
    """Delete the way Explorer does, to the Recycle Bin, so a slip is undoable."""
    if os.name != "nt":
        path.unlink()
        return
    import ctypes
    from ctypes import wintypes

    class _FileOperation(ctypes.Structure):
        _fields_ = [
            ("hwnd", wintypes.HWND), ("wFunc", wintypes.UINT),
            ("pFrom", wintypes.LPCWSTR), ("pTo", wintypes.LPCWSTR),
            ("fFlags", wintypes.WORD), ("fAnyOperationsAborted", wintypes.BOOL),
            ("hNameMappings", ctypes.c_void_p), ("lpszProgressTitle", wintypes.LPCWSTR),
        ]

    operation = _FileOperation()
    operation.hwnd = None
    operation.wFunc = 3  # FO_DELETE
    operation.pFrom = f"{path}\0\0"  # the list ends with a second NUL
    # SILENT | NOCONFIRMATION | ALLOWUNDO | NOERRORUI
    operation.fFlags = 0x0004 | 0x0010 | 0x0040 | 0x0400
    result = ctypes.windll.shell32.SHFileOperationW(ctypes.byref(operation))
    if result != 0 or operation.fAnyOperationsAborted or path.exists():
        raise OSError(f"无法删除文件（{path.name}）。")


class WorkPicker:
    """One work at a time: list its pictures, then apply what the user kept."""

    def __init__(self, downloads_root: Path | None = None, *, gallery=None, download=None) -> None:
        self.root = Path(downloads_root or ROOT / "downloads")
        self._gallery = gallery or self._douyin_gallery
        self._download = download or self._download_into
        self._remembered: dict[str, tuple[float, list[dict]]] = {}

    @staticmethod
    async def _douyin_gallery(post_id: str) -> list[dict]:
        """Every picture of the work, straight from the work's own address."""
        from social_image_mcp.server import search_images

        result = await search_images(
            query=f"https://www.douyin.com/video/{post_id}", platforms=["douyin"],
            max_results=200, media_type="images", download=False,
            retrieval_mode="sources", use_cache=False,
        )
        pictures = [item for item in result.get("items") or []
                    if item.get("media_type", "image") == "image"]
        if pictures:
            return pictures
        error = ((result.get("platforms") or {}).get("douyin") or {}).get("error") or result.get("error") or {}
        message = error.get("message") if isinstance(error, dict) else str(error)
        raise RuntimeError(f"没有取到这个作品的图片：{message or '平台没有返回内容'}")

    @staticmethod
    async def _download_into(items: list[dict], folder: Path) -> list:
        from social_image_mcp.models import ImageCandidate
        from social_image_mcp.server import service

        candidates = [ImageCandidate.model_validate(item) for item in items]
        return await service.download(candidates, str(folder), 3, 0, 0, resume=True)

    async def _pictures(self, post_id: str) -> list[dict]:
        remembered = self._remembered.get(post_id)
        if remembered and time.monotonic() - remembered[0] < GALLERY_TTL_SECONDS:
            return remembered[1]
        pictures = await self._gallery(post_id)
        if not isinstance(pictures, list) or not pictures:
            raise RuntimeError("没有取到这个作品的图片。")
        self._remembered = {post_id: (time.monotonic(), pictures)}
        return pictures

    async def images(self, body: dict) -> dict:
        post_id = work_id((body or {}).get("post_id"))
        folder = account_folder((body or {}).get("folder"), self.root)
        pictures = await self._pictures(post_id)
        return {"ok": True, "post_id": post_id, "folder": str(folder),
                "items": describe(pictures, saved_pictures(folder, post_id))}

    async def select(self, body: dict) -> dict:
        """Keep the chosen pictures: remove the others, fetch the ones not there yet."""
        body = body or {}
        post_id = work_id(body.get("post_id"))
        folder = account_folder(body.get("folder"), self.root)
        keep_values = body.get("keep")
        if not isinstance(keep_values, list) or len(keep_values) > MAX_KEEP or any(
                isinstance(value, bool) or not isinstance(value, int) for value in keep_values):
            raise ValueError("选择内容格式无效，请重新选择。")
        pictures = await self._pictures(post_id)
        numbers = {int(item.get("media_index") or 0) for item in pictures}
        keep = set(keep_values)
        if not keep <= numbers:
            raise ValueError("选择里有不属于这个作品的图片，请重新打开后重试。")
        saved = saved_pictures(folder, post_id)
        removed = 0
        for index, record in sorted(saved.items()):
            if index not in keep:
                _recycle(Path(record["path"]))
                removed += 1
        wanted = [item for item in pictures if int(item.get("media_index") or 0) in keep
                  and int(item.get("media_index") or 0) not in saved]
        added, failed = 0, []
        if wanted:
            creator_id = next((record["creator_id"] for record in saved.values() if record["creator_id"]), "")
            # The folder is the account's: its records carry the account, so the
            # new files are filed the same way as the ones already there.
            wanted = [dict(item, creator_id=item.get("creator_id") or creator_id) for item in wanted]
            # Ask for a picture from the address the manifest recorded for it,
            # so what comes back is the same file as before. Read the addresses
            # before the lines are taken off the manifest.
            recorded = recorded_addresses(folder, post_id)
            for position, item in enumerate(wanted):
                index = int(item.get("media_index") or 0)
                if index in recorded:
                    wanted[position] = dict(item, image_url=recorded[index])
            forget_pictures(folder, post_id, {int(item["media_index"]) for item in wanted})
            for record in await self._download(wanted, folder):
                if record.status in SAVED and record.path:
                    added += 1
                else:
                    failed.append(str(record.error or f"未下载（{record.status}）")[:120])
        rewrite_index(folder)
        return {"ok": True, "post_id": post_id, "folder": str(folder), "removed": removed, "added": added,
                "failed": len(failed), "errors": failed,
                "items": describe(pictures, saved_pictures(folder, post_id))}
