"""Searching indexers through Prowlarr and working out each result's info hash."""
import asyncio
import hashlib
import logging

import httpx

from . import config
from .torrents import hash_from_magnet, hash_from_torrent

log = logging.getLogger("bookdrop.prowlarr")


async def search(client: httpx.AsyncClient, query: str) -> list[dict]:
    params = [("query", query), ("type", "search"), ("limit", "100")]
    params += [("categories", c.strip()) for c in config.PROWLARR_CATEGORIES]
    params += [("indexerIds", i.strip()) for i in config.PROWLARR_INDEXER_IDS]
    r = await client.get(
        f"{config.PROWLARR_URL}/api/v1/search",
        params=params,
        headers={"X-Api-Key": config.PROWLARR_API_KEY},
        timeout=90,
    )
    r.raise_for_status()
    releases = []
    for item in r.json():
        if item.get("protocol", "torrent") != "torrent":
            continue
        magnet = item.get("magnetUrl") or None
        guid = item.get("guid") or item.get("downloadUrl") or item.get("title", "")
        releases.append({
            "id": hashlib.sha1(guid.encode()).hexdigest()[:16],
            "title": item.get("title", "").strip(),
            "size": item.get("size") or 0,
            "seeders": item.get("seeders") or 0,
            "indexer": item.get("indexer", ""),
            "hash": (item.get("infoHash") or "").lower() or hash_from_magnet(magnet),
            "magnet": magnet,
            "download_url": item.get("downloadUrl") or None,
        })
    return releases


async def fetch_download(client: httpx.AsyncClient, url: str) -> tuple[str | None, bytes | None]:
    """Follow a Prowlarr download link. Returns (magnet, torrent_bytes)."""
    for _ in range(6):
        r = await client.get(url, follow_redirects=False, timeout=30)
        if r.is_redirect:
            location = r.headers.get("location", "")
            if location.startswith("magnet:"):
                return location, None
            url = str(r.url.join(location))
            continue
        r.raise_for_status()
        body = r.content
        if body.startswith(b"magnet:"):
            return body.decode(errors="ignore").strip(), None
        if body[:1] == b"d":
            return None, body
        return None, None
    return None, None


async def fill_missing_hashes(client: httpx.AsyncClient, releases: list[dict], limit: int = 40) -> None:
    """Some indexers only give a .torrent link; download it to learn the hash."""
    todo = [r for r in releases if not r["hash"] and r["download_url"]][:limit]
    sem = asyncio.Semaphore(8)

    async def one(rel: dict) -> None:
        async with sem:
            try:
                magnet, data = await fetch_download(client, rel["download_url"])
            except Exception as e:  # indexer hiccups shouldn't sink the search
                log.debug("hash lookup failed for %s: %s", rel["title"], e)
                return
            if magnet:
                rel["magnet"] = magnet
                rel["hash"] = hash_from_magnet(magnet)
            elif data:
                rel["hash"] = hash_from_torrent(data)

    await asyncio.gather(*(one(r) for r in todo))
