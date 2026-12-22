"""AudiobookBay search, built in (Prowlarr no longer ships an AudiobookBay indexer).

Search pages list the books; each book's own page holds the info hash and trackers, which
we turn into a magnet link. Hashes never change, so they are cached on disk per book page.
"""
import asyncio
import hashlib
import time
import json
import logging
import os
import re
from urllib.parse import quote, quote_plus, urljoin

import httpx
from bs4 import BeautifulSoup

from . import config, vpn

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


# Be gentle: short timeouts, few requests at once, search results reused for an hour, and after
# the site stops answering, leave it alone for a while instead of making every search wait.
TIMEOUT = httpx.Timeout(20, connect=8)
DETAIL_CONCURRENCY = 2
SEARCH_CACHE_SECONDS = 3600
BACKOFF_SECONDS = 15 * 60
_search_cache: dict[str, tuple[float, list[dict]]] = {}
_down_until = 0.0

# How it's going, for the health check. Searches count too, so the site is only loaded just to
# check on it when nobody has searched for a while.
fails = 0            # failures in a row, at least BACKOFF_SECONDS apart
last_error = ""
_last_try = 0.0
_tasks: set[asyncio.Task] = set()


class Unavailable(Exception):
    """AudiobookBay isn't usable. `blocked`: it may be refusing this address, so another may work."""

    def __init__(self, message: str, blocked: bool = False):
        super().__init__(message)
        self.blocked = blocked


# ProxyError: through the VPN, a site that doesn't answer shows up as the proxy failing.
_NO_ANSWER = (httpx.TimeoutException, httpx.NetworkError, httpx.ProxyError, httpx.RemoteProtocolError)


def _check_status(r: httpx.Response) -> None:
    if r.status_code in (403, 429) or r.status_code >= 500:
        raise Unavailable(f"answered HTTP {r.status_code}", blocked=r.status_code in (403, 429))
    r.raise_for_status()


def _worked() -> None:
    global fails, last_error, _last_try
    fails, last_error, _last_try = 0, "", time.time()


def _failed(e: Exception) -> str:
    """Leave the site alone for a while and, if it may be blocking us, move the VPN meanwhile."""
    global fails, last_error, _last_try, _down_until
    why = str(e) if isinstance(e, Unavailable) else f"{type(e).__name__}: {e}".rstrip(": ")
    if time.time() < _down_until:
        return why  # another request already reported this
    fails += 1
    last_error, _last_try = why, time.time()
    _down_until = time.time() + BACKOFF_SECONDS
    if vpn.enabled() and (e.blocked if isinstance(e, Unavailable) else True):
        task = asyncio.create_task(vpn.switch(why))
        _tasks.add(task)
        task.add_done_callback(_tasks.discard)
    return why


async def check(client: httpx.AsyncClient) -> None:
    """Load the front page, but only if nothing has used the site lately. Updates `fails`."""
    hours = config.ABB_RETRY_HOURS if fails else config.ABB_CHECK_HOURS
    if time.time() < max(_down_until, _last_try + hours * 3600):
        return
    try:
        r = await http(client).get(config.ABB_URL + "/", headers=HEADERS, timeout=TIMEOUT,
                                   follow_redirects=True)
        _check_status(r)
    except (*_NO_ANSWER, httpx.HTTPStatusError, Unavailable) as e:
        _failed(e)
    else:
        _worked()


_proxied: httpx.AsyncClient | None = None


def http(client: httpx.AsyncClient) -> httpx.AsyncClient:
    """The connection to use for AudiobookBay: through ABB_PROXY (the VPN) when it's set, so only
    AudiobookBay sees the VPN's address and everything else stays on the home connection."""
    global _proxied
    if not config.ABB_PROXY:
        return client
    if _proxied is None:
        _proxied = httpx.AsyncClient(proxy=config.ABB_PROXY)
    return _proxied


async def _details(client: httpx.AsyncClient, url: str) -> dict | None:
    if url in _cache:
        return _cache[url]
    if time.time() < _down_until:
        return None  # blocked partway through this search: don't keep asking
    r = await client.get(url, headers=HEADERS, timeout=TIMEOUT, follow_redirects=True)
    _check_status(r)
    info = parse_details(r.text)
    if info:
        async with _lock:
            _cache[url] = info
            _save()
    return info


async def search(client: httpx.AsyncClient, query: str) -> list[dict]:
    key = " ".join(query.lower().split())
    hit = _search_cache.get(key)
    if hit and time.time() - hit[0] < SEARCH_CACHE_SECONDS:
        return [dict(r) for r in hit[1]]
    if time.time() < _down_until:
        mins = round((_down_until - time.time()) / 60)
        raise Unavailable(f"not answering earlier; trying again in about {mins} min")
    client = http(client)
    base = config.ABB_URL
    posts: list[dict] = []
    try:
        for page in range(1, config.ABB_PAGES + 1):
            path = "/" if page == 1 else f"/page/{page}/"
            r = await client.get(f"{base}{path}?s={quote_plus(key)}",
                                 headers=HEADERS, timeout=TIMEOUT, follow_redirects=True)
            if r.status_code == 404 and page > 1:
                break
            _check_status(r)
            posts += parse_search(r.text, base)
            has_next = f"/page/{page + 1}/" in r.text
            if not has_next or len(posts) >= config.ABB_MAX_RESULTS:
                break
    except (*_NO_ANSWER, Unavailable) as e:
        raise Unavailable(f"not answering ({_failed(e)}); skipping it for {BACKOFF_SECONDS // 60} min")
    _worked()
    posts = posts[:config.ABB_MAX_RESULTS]

    sem = asyncio.Semaphore(DETAIL_CONCURRENCY)

    async def one(post: dict) -> dict | None:
        async with sem:
            try:
                info = await _details(client, post["url"])
            except (httpx.HTTPError, Unavailable) as e:
                if isinstance(e, Unavailable) and e.blocked:
                    _failed(e)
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

    results = [r for r in await asyncio.gather(*(one(p) for p in posts)) if r]
    if time.time() >= _down_until:  # don't keep a list that a block cut short
        _search_cache[key] = (time.time(), results)
    if len(_search_cache) > 300:
        _search_cache.pop(next(iter(_search_cache)))
    return [dict(r) for r in results]
