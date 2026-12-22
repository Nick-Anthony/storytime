"""Downloads a book's files from TorBox into the library, using TorBox's direct links.

That skips waiting for TorBox's WebDAV to list a new download (up to 15 minutes). Files are
fetched into a hidden folder first and only moved into Author/Title once every one is complete,
so Audiobookshelf never sees half a book.
"""
import asyncio
import logging
import os
import shutil
import time

import httpx

from . import config, library, storage, torbox
from .titles import safe_name

log = logging.getLogger("bookdrop.download")

ATTEMPTS = 5
RETRY_SECONDS = 10
CHUNK = 1024 * 1024
_one_at_a_time = asyncio.Lock()  # also keeps the free-space check honest


class DownloadError(Exception):
    """Messages here never include the link: TorBox's links work for anyone who has them."""


class NoRoom(DownloadError):
    pass


def plan(torrent: dict) -> list[dict]:
    """The files worth having: id, size, and path inside the book folder (same as library links use)."""
    files = [f for f in torrent.get("files") or [] if f.get("name")]
    paths = [str(f["name"]).strip("/").split("/") for f in files]
    if paths and all(len(p) > 1 and p[0] == paths[0][0] for p in paths):
        paths = [p[1:] for p in paths]  # drop the torrent's own folder
    out, seen = [], set()
    for f, p in zip(files, paths):
        inner = "/".join(safe_name(part, "file") for part in p)
        if os.path.splitext(p[-1])[1].lower() in library.KEEP_EXT and inner not in seen:
            seen.add(inner)
            out.append({"id": int(f["id"]), "size": int(f.get("size") or 0), "path": inner})
    if not any(os.path.splitext(f["path"])[1].lower() in library.AUDIO_EXT for f in out):
        raise DownloadError("TorBox lists no audio files for it")
    return out


async def _fetch(client: httpx.AsyncClient, torrent_id: int, f: dict, path: str, on_bytes) -> None:
    """One file, carrying on from where it stopped if the connection drops or the app restarts."""
    os.makedirs(os.path.dirname(path), exist_ok=True)
    problem = ""
    for attempt in range(ATTEMPTS):
        if attempt:
            await asyncio.sleep(RETRY_SECONDS)
        have = os.path.getsize(path) if os.path.exists(path) else 0
        if f["size"] and have == f["size"]:
            on_bytes(path, have)
            return
        if have > f["size"]:
            have = 0
        try:
            url = await torbox.download_link(client, torrent_id, f["id"])
            headers = {"Range": f"bytes={have}-"} if have else {}
            async with client.stream("GET", url, headers=headers, follow_redirects=True,
                                     timeout=httpx.Timeout(60, connect=20)) as r:
                if r.status_code not in (200, 206):
                    problem = f"HTTP {r.status_code}"
                    continue
                if r.status_code == 200:
                    have = 0  # it's sending the whole file again
                with open(path, "ab" if have else "wb") as out:
                    async for chunk in r.aiter_bytes(CHUNK):
                        await asyncio.to_thread(out.write, chunk)
                        have += len(chunk)
                        on_bytes(path, have)
            if not f["size"] or have == f["size"]:
                return
            problem = f"got {have} of {f['size']} bytes"
        except (httpx.HTTPError, torbox.TorBoxError) as e:
            problem = type(e).__name__ if isinstance(e, httpx.HTTPError) else str(e)
        log.info("download of %s interrupted (%s)", f["path"], problem)
    raise DownloadError(f"couldn't download {f['path']}: {problem}")


def _move_in(files: list[dict], incoming: str, dest: str) -> None:
    for f in files:
        target = os.path.join(dest, *f["path"].split("/"))
        os.makedirs(os.path.dirname(target), exist_ok=True)
        os.replace(os.path.join(incoming, *f["path"].split("/")), target)  # replaces a link, if any


async def book(client: httpx.AsyncClient, torrent: dict, job_id: str, rel_path: str, on_progress) -> None:
    """Download a book to LIBRARY_DIR/rel_path. on_progress gets 0..1. Raises if it can't."""
    files = plan(torrent)
    total = sum(f["size"] for f in files)
    incoming = os.path.join(config.LIBRARY_DIR, storage.INCOMING, job_id)
    async with _one_at_a_time:
        done: dict[str, int] = {}
        for f in files:
            p = os.path.join(incoming, *f["path"].split("/"))
            done[p] = os.path.getsize(p) if os.path.exists(p) else 0
        if not storage.has_room(total - sum(done.values())):
            await asyncio.to_thread(shutil.rmtree, incoming, True)
            raise NoRoom(f"it needs {storage.size(total)}, and only {storage.size(storage.disk()[0])} is free "
                         f"({config.MIN_FREE_GB:g} GB is kept spare)")
        last = 0.0

        def on_bytes(path: str, have: int) -> None:
            nonlocal last
            done[path] = have
            if total and time.monotonic() - last > 3:
                last = time.monotonic()
                on_progress(min(sum(done.values()) / total, 1.0))

        started = time.monotonic()
        try:
            for f in files:
                await _fetch(client, int(torrent["id"]), f, os.path.join(incoming, *f["path"].split("/")), on_bytes)
            await asyncio.to_thread(_move_in, files, incoming, os.path.join(config.LIBRARY_DIR, *rel_path.split("/")))
        except Exception:  # not on cancel: after a restart it carries on from what's there
            await asyncio.to_thread(shutil.rmtree, incoming, True)
            raise
        await asyncio.to_thread(shutil.rmtree, incoming, True)
        log.info("downloaded %s (%s in %.0fs)", rel_path, storage.size(total), time.monotonic() - started)
