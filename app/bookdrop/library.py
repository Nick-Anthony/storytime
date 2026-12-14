"""Getting a TorBox download to show up in Audiobookshelf.

TorBox WebDAV (mounted by rclone) -> folder appears in the mount -> Audiobookshelf scans the
mount -> we find the new item and quick-match it so it gets a proper cover, title and author.
"""
import asyncio
import logging
import os

import httpx

from . import config
from .titles import group_key

log = logging.getLogger("bookdrop.library")


def abs_configured() -> bool:
    return bool(config.ABS_URL and config.ABS_TOKEN and config.ABS_LIBRARY_ID)


def _abs_headers() -> dict:
    return {"Authorization": f"Bearer {config.ABS_TOKEN}"}


_webdav_refresh_works = True


async def refresh_listing(client: httpx.AsyncClient) -> None:
    """Ask TorBox to rebuild its WebDAV listing, then rclone to forget its cached listing."""
    global _webdav_refresh_works
    if _webdav_refresh_works:
        try:
            r = await client.get(f"{config.TORBOX_WEBDAV_URL}/refresh/",
                                 auth=("torbox", config.TORBOX_API_KEY), timeout=30)
            if r.status_code in (401, 403, 404, 405):
                # Not available with API-key logins; TorBox still refreshes by itself every 15 min.
                _webdav_refresh_works = False
                log.info("TorBox WebDAV manual refresh unavailable (HTTP %s); relying on its "
                         "15-minute auto refresh", r.status_code)
        except httpx.HTTPError as e:
            log.info("TorBox WebDAV refresh failed (it refreshes by itself every 15 min): %s", e)
    if config.RCLONE_RC_URL:
        try:
            await client.post(f"{config.RCLONE_RC_URL}/vfs/refresh", json={"recursive": False}, timeout=60)
        except httpx.HTTPError as e:
            log.info("rclone refresh failed: %s", e)


def _list_mount() -> list[str]:
    try:
        return os.listdir(config.TORBOX_MOUNT_DIR)
    except OSError as e:
        log.warning("can't read the TorBox mount at %s: %s", config.TORBOX_MOUNT_DIR, e)
        return []


async def find_in_mount(torrent_name: str) -> str | None:
    """The top-level entry in the mount for this download (exact name first, then a loose match)."""
    entries = await asyncio.to_thread(_list_mount)
    if torrent_name in entries:
        return torrent_name
    want = group_key(torrent_name)
    for entry in entries:
        if group_key(os.path.splitext(entry)[0]) == want:
            return entry
    return None


async def mount_ok() -> bool:
    return await asyncio.to_thread(os.path.isdir, config.TORBOX_MOUNT_DIR)


async def scan(client: httpx.AsyncClient) -> None:
    if not abs_configured():
        return
    r = await client.post(f"{config.ABS_URL}/api/libraries/{config.ABS_LIBRARY_ID}/scan",
                          headers=_abs_headers(), timeout=30)
    r.raise_for_status()


async def find_item(client: httpx.AsyncClient, rel_path: str) -> dict | None:
    r = await client.get(f"{config.ABS_URL}/api/libraries/{config.ABS_LIBRARY_ID}/items",
                         params={"limit": 0, "minified": 1}, headers=_abs_headers(), timeout=60)
    r.raise_for_status()
    for item in r.json().get("results", []):
        if item.get("relPath") == rel_path or str(item.get("path", "")).endswith("/" + rel_path):
            return item
    return None


async def quick_match(client: httpx.AsyncClient, item_id: str, title: str, author: str) -> None:
    body = {"provider": "audible", "overrideDefaults": True}
    if title:
        body["title"] = title
    if author:
        body["author"] = author
    r = await client.post(f"{config.ABS_URL}/api/items/{item_id}/match",
                          json=body, headers=_abs_headers(), timeout=120)
    r.raise_for_status()
