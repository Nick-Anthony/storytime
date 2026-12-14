"""AudiobookBay search, built in (Prowlarr no longer ships an AudiobookBay indexer).

Search pages list the books; each book's own page holds the info hash and trackers, which
we turn into a magnet link. Hashes never change, so they are cached on disk per book page.
"""
import asyncio
import hashlib
import json
import logging
import os
import re
from urllib.parse import quote, quote_plus, urljoin

import httpx
from bs4 import BeautifulSoup

from . import config

log = logging.getLogger("bookdrop.abb")

# AudiobookBay answers 404 to anything that doesn't look like a web browser.
HEADERS = {
    "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
                  "(KHTML, like Gecko) Chrome/131.0 Safari/537.36",
    "Accept": "text/html,application/xhtml+xml",
    "Accept-Language": "en-US,en;q=0.9",
}

_HASH = re.compile(r"<td>\s*Info Hash:\s*</td>\s*<td[^>]*>\s*([0-9a-fA-F]{40})\s*</td>", re.I)
_TRACKER = re.compile(r"<td[^>]*>\s*(?:Tracker|Announce URL):\s*</td>\s*<td[^>]*>\s*([^<\s]+)\s*</td>", re.I)
_SIZE = re.compile(r"File Size:\s*(?:<[^>]+>\s*)*([\d.,]+)\s*(?:<[^>]+>\s*)*([KMGT])B", re.I)
_FORMAT = re.compile(r"Format:\s*(?:<[^>]+>\s*)*([A-Za-z0-9]+)", re.I)
_UNITS = {"K": 1024, "M": 1024 ** 2, "G": 1024 ** 3, "T": 1024 ** 4}

_cache: dict[str, dict] = {}
_path = os.path.join(config.DATA_DIR, "abb_hashes.json")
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


def _size(html: str) -> int:
    m = _SIZE.search(html)
    if not m:
        return 0
    try:
        return int(float(m.group(1).replace(",", "")) * _UNITS[m.group(2).upper()])
    except (ValueError, KeyError):
        return 0


def parse_search(html: str, base: str) -> list[dict]:
    """The books listed on one search results page."""
    soup = BeautifulSoup(html, "html.parser")
    posts = []
    for post in soup.select("div.post"):
        link = post.select_one("div.postTitle h2 a[href]")
        if not link:
            continue
        content = post.select_one("div.postContent")
        content_html = str(content) if content else ""
        fmt = _FORMAT.search(content_html)
        img = content.select_one("img[src]") if content else None
        posts.append({
            "title": link.get_text(" ", strip=True),
            "url": urljoin(base + "/", link["href"]),
            "size": _size(content_html),
            "format": fmt.group(1).lower() if fmt else "",
            "cover": img["src"] if img and img["src"].startswith("https://") else "",
        })
    return posts


def parse_details(html: str) -> dict | None:
    m = _HASH.search(html)
    if not m:
        return None
    trackers = list(dict.fromkeys(_TRACKER.findall(html)))
    return {"hash": m.group(1).lower(), "trackers": trackers[:20]}


def magnet(info_hash: str, title: str, trackers: list[str]) -> str:
    parts = [f"magnet:?xt=urn:btih:{info_hash}", f"dn={quote(title)}"]
    parts += [f"tr={quote(t, safe='')}" for t in trackers]
    return "&".join(parts)


async def _details(client: httpx.AsyncClient, url: str) -> dict | None:
    if url in _cache:
        return _cache[url]
    r = await client.get(url, headers=HEADERS, timeout=30, follow_redirects=True)
    r.raise_for_status()
    info = parse_details(r.text)
    if info:
        async with _lock:
            _cache[url] = info
            _save()
    return info


async def search(client: httpx.AsyncClient, query: str) -> list[dict]:
    base = config.ABB_URL
    posts: list[dict] = []
    for page in range(1, config.ABB_PAGES + 1):
        path = "/" if page == 1 else f"/page/{page}/"
        r = await client.get(f"{base}{path}?s={quote_plus(query.lower())}",
                             headers=HEADERS, timeout=30, follow_redirects=True)
        if r.status_code == 404 and page > 1:
            break
        r.raise_for_status()
        posts += parse_search(r.text, base)
        has_next = f"/page/{page + 1}/" in r.text
        if not has_next or len(posts) >= config.ABB_MAX_RESULTS:
            break
    posts = posts[:config.ABB_MAX_RESULTS]

    sem = asyncio.Semaphore(4)

    async def one(post: dict) -> dict | None:
        async with sem:
            try:
                info = await _details(client, post["url"])
            except httpx.HTTPError as e:
                log.info("couldn't read %s: %s", post["url"], e)
                return None
        if not info:
            return None
        return {
            "id": hashlib.sha1(post["url"].encode()).hexdigest()[:16],
            "title": post["title"],
            "size": post["size"],
            "seeders": 0,  # not shown on AudiobookBay
            "indexer": "AudiobookBay",
            "hash": info["hash"],
            "magnet": magnet(info["hash"], post["title"], info["trackers"]),
            "download_url": None,
            "format": post["format"],
            "cover": post["cover"],
        }

    results = await asyncio.gather(*(one(p) for p in posts))
    return [r for r in results if r]
