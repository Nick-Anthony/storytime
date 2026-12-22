"""The small slice of the TorBox API this app needs."""
import httpx

from . import config


class TorBoxError(Exception):
    pass


def _headers() -> dict:
    return {"Authorization": f"Bearer {config.TORBOX_API_KEY}"}


def _data(r: httpx.Response):
    try:
        body = r.json()
    except ValueError:
        raise TorBoxError(f"TorBox returned HTTP {r.status_code}")
    if not body.get("success"):
        raise TorBoxError(body.get("detail") or body.get("error") or f"HTTP {r.status_code}")
    return body.get("data")


async def check_cached(client: httpx.AsyncClient, hashes: list[str]) -> set[str]:
    cached: set[str] = set()
    hashes = sorted({h.lower() for h in hashes if h})
    for start in range(0, len(hashes), 50):
        chunk = hashes[start:start + 50]
        r = await client.get(
            f"{config.TORBOX_BASE}/torrents/checkcached",
            params={"hash": ",".join(chunk), "format": "object", "list_files": "false"},
            headers=_headers(),
            timeout=30,
        )
        data = _data(r) or {}
        if isinstance(data, dict):
            cached |= {k.lower() for k in data}
        elif isinstance(data, list):
            cached |= {str(d.get("hash", "")).lower() for d in data if isinstance(d, dict)}
    return cached


def magnet_for(info_hash: str) -> str:
    return f"magnet:?xt=urn:btih:{info_hash}"


async def add(client: httpx.AsyncClient, *, magnet: str | None, torrent: bytes | None) -> int:
    # No custom name: TorBox then uses the torrent's own name, which is also its WebDAV folder.
    # Re-adding the same torrent later gives the same folder, so Audiobookshelf keeps her progress.
    form = {"seed": "3", "allow_zip": "true"}
    files = None
    if magnet:
        form["magnet"] = magnet
    elif torrent:
        files = {"file": ("book.torrent", torrent, "application/x-bittorrent")}
    else:
        raise TorBoxError("No magnet or torrent file for this book")
    r = await client.post(
        f"{config.TORBOX_BASE}/torrents/createtorrent",
        data=form, files=files, headers=_headers(), timeout=60,
    )
    data = _data(r) or {}
    torrent_id = data.get("torrent_id") or data.get("id")
    if not torrent_id:
        raise TorBoxError("TorBox did not return a torrent id")
    return int(torrent_id)


async def download_link(client: httpx.AsyncClient, torrent_id: int, file_id: int) -> str:
    """A temporary direct link to one file. Keep it out of logs: it works for anyone who has it."""
    r = await client.get(
        f"{config.TORBOX_BASE}/torrents/requestdl",
        params={"token": config.TORBOX_API_KEY, "torrent_id": torrent_id, "file_id": file_id},
        headers=_headers(), timeout=30,
    )
    url = _data(r)
    if not isinstance(url, str) or not url.startswith("https://"):
        raise TorBoxError("TorBox did not return a download link")
    return url


async def my_torrents(client: httpx.AsyncClient) -> list[dict]:
    r = await client.get(
        f"{config.TORBOX_BASE}/torrents/mylist",
        params={"bypass_cache": "true"}, headers=_headers(), timeout=30,
    )
    return _data(r) or []


async def find_by_hash(client: httpx.AsyncClient, info_hash: str) -> dict | None:
    for t in await my_torrents(client):
        if str(t.get("hash", "")).lower() == info_hash.lower():
            return t
    return None


async def get(client: httpx.AsyncClient, torrent_id: int) -> dict:
    r = await client.get(
        f"{config.TORBOX_BASE}/torrents/mylist",
        params={"id": torrent_id, "bypass_cache": "true"}, headers=_headers(), timeout=30,
    )
    data = _data(r)
    if isinstance(data, list):
        data = next((t for t in data if t.get("id") == torrent_id), None)
    if not data:
        raise TorBoxError("Torrent not found on TorBox")
    return data
