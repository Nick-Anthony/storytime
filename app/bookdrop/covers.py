"""Book covers and tidy title/author, from Apple Books then Open Library. Cached on disk."""
import asyncio
import json
import logging
import os

import httpx

from . import config
from .titles import clean, group_key, overlap

log = logging.getLogger("bookdrop.covers")

_cache: dict[str, dict] = {}
_path = os.path.join(config.DATA_DIR, "covers.json")
_sem = asyncio.Semaphore(3)
_lock = asyncio.Lock()


def load() -> None:
    try:
        with open(_path, encoding="utf-8") as f:
            _cache.update(json.load(f))
    except (OSError, ValueError):
        pass


def _save() -> None:
    tmp = _path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(_cache, f)
    os.replace(tmp, _path)


def _tidy(title: str) -> str:
    return clean(title).replace(" - ", ": ") if title else title


async def _apple(client: httpx.AsyncClient, query: str) -> dict | None:
    r = await client.get(
        "https://itunes.apple.com/search",
        params={"term": query, "media": "audiobook", "entity": "audiobook", "limit": 8},
        timeout=15,
    )
    r.raise_for_status()
    best, best_score = None, 0.0
    for item in r.json().get("results", []):
        title = item.get("collectionName") or ""
        author = item.get("artistName") or ""
        # How much of the real title shows up in the release name, plus an author bonus.
        score = overlap(clean(title), query) + 0.5 * overlap(author, query)
        if score > best_score:
            best, best_score = item, score
    if not best or best_score < 0.6:
        return None
    art = best.get("artworkUrl100") or best.get("artworkUrl60") or ""
    return {
        "title": _tidy(best.get("collectionName", "")),
        "author": best.get("artistName", ""),
        "cover": art.replace("100x100bb", "600x600bb").replace("60x60bb", "600x600bb"),
    }


async def _openlibrary(client: httpx.AsyncClient, query: str) -> dict | None:
    r = await client.get(
        "https://openlibrary.org/search.json",
        params={"q": query, "limit": 5, "fields": "title,author_name,cover_i"},
        headers={"User-Agent": "bookdrop-homelab/1.0"},
        timeout=15,
    )
    r.raise_for_status()
    for doc in r.json().get("docs", []):
        if not doc.get("cover_i") or overlap(doc.get("title", ""), query) < 0.6:
            continue
        return {
            "title": doc.get("title", ""),
            "author": ", ".join(doc.get("author_name", [])[:2]),
            "cover": f"https://covers.openlibrary.org/b/id/{doc['cover_i']}-L.jpg",
        }
    return None


async def lookup(client: httpx.AsyncClient, release_title: str) -> dict:
    key = group_key(release_title)
    if key in _cache:
        return _cache[key]
    query = clean(release_title).replace(" - ", " ")
    meta, failed = None, False
    async with _sem:
        for source in (_apple, _openlibrary):
            try:
                meta = await source(client, query)
            except Exception as e:  # rate limits etc: try the next source, don't cache
                log.info("cover lookup via %s failed: %s", source.__name__, e)
                failed = True
                continue
            if meta:
                break
    result = meta or {}
    if meta or not failed:
        async with _lock:
            _cache[key] = result
            _save()
    return result
