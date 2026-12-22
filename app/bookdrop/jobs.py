"""Book requests.

A request: add to TorBox -> wait until TorBox has it -> download it into the library ->
Audiobookshelf scan -> quick match. If it can't be downloaded (disk nearly full, or
DOWNLOAD_BOOKS=false), wait for its folder in the rclone mount and link to that instead.

Finished requests are kept (even when hidden from "My books") so the healer can re-add any
book that disappears from the TorBox account. Same torrent = same folder name, so
Audiobookshelf sees the same book again and her listening position is kept.
"""
import asyncio
import json
import logging
import os
import time
import uuid

import httpx

from . import auth, config, download, library, notify, storage, torbox

log = logging.getLogger("bookdrop.jobs")

ACTIVE = {"queued", "adding", "waiting", "linking"}
WISHED = "wished"            # not cached on TorBox: waiting for you to add it
UNAVAILABLE = "unavailable"  # you said no
WAIT_LIMIT_SECONDS = 6 * 3600
UNCACHED_WAIT_LIMIT_SECONDS = 7 * 24 * 3600  # a real download can take days with few seeders
MOUNT_WAIT_SECONDS = 25 * 60   # TorBox's WebDAV refreshes on its own every 15 minutes
ABS_WAIT_SECONDS = 20 * 60
ABS_RESCAN_SECONDS = 5 * 60

_jobs: dict[str, dict] = {}
_path = os.path.join(config.DATA_DIR, "jobs.json")
_torrent_dir = os.path.join(config.DATA_DIR, "torrents")
_tasks: set[asyncio.Task] = set()


def load() -> None:
    os.makedirs(_torrent_dir, exist_ok=True)
    try:
        with open(_path, encoding="utf-8") as f:
            for job in json.load(f):
                _jobs[job["id"]] = job
    except (OSError, ValueError):
        pass


def _save() -> None:
    tmp = _path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(list(_jobs.values()), f, indent=1)
    os.replace(tmp, _path)


def _update(job: dict, **fields) -> None:
    job.update(fields, updated=time.time())
    _save()


def public(job: dict) -> dict:
    keys = ("id", "title", "author", "cover", "status", "progress", "message", "created")
    return {k: job.get(k) for k in keys}


def all_jobs() -> list[dict]:
    shown = (public(j) for j in _jobs.values() if not j.get("hidden"))
    return sorted(shown, key=lambda j: j["created"], reverse=True)


def find_by_hash(info_hash: str) -> dict | None:
    for j in _jobs.values():
        if info_hash and j.get("hash") == info_hash and j["status"] != "error":
            return j
    return None


def unhide(job: dict) -> None:
    if job.get("hidden"):
        job["hidden"] = False
        _save()


def remove(job_id: str) -> bool:
    """Hide from "My books". Failed requests are deleted; finished ones are kept for the healer."""
    job = _jobs.get(job_id)
    if not job or job["status"] in ACTIVE:
        return False
    if job["status"] in ("error", UNAVAILABLE):
        _jobs.pop(job_id)
    else:
        job["hidden"] = True
    _save()
    return True


def create(*, release: dict, title: str, author: str, cover: str, torrent: bytes | None,
           wish: bool = False, requested_by: str = "") -> dict:
    job_id = uuid.uuid4().hex[:12]
    if torrent:
        with open(os.path.join(_torrent_dir, job_id + ".torrent"), "wb") as f:
            f.write(torrent)
    job = {
        "id": job_id,
        "title": title or release["title"],
        "author": author,
        "cover": cover,
        "release_title": release["title"],
        "hash": release.get("hash"),
        "magnet": release.get("magnet"),
        "torrent_id": None,
        "torrent_name": None,
        "folder": None,
        "abs_item_id": None,
        "status": "queued",
        "progress": 0.0,
        "message": "In line",
        "created": time.time(),
        "requested_by": requested_by,
        "size": release.get("size", 0),
        "seeders": release.get("seeders", 0),
        "format": release.get("format", ""),
        "indexer": release.get("indexer", ""),
    }
    _jobs[job_id] = job
    if wish:
        job.update(status=WISHED, uncached=True, progress=0.0,
                   message="Asked for it. It'll show up here once it's ready.")
        _save()
        _start(_announce_wish(job))
        return job
    _save()
    _start(_run_demo(job) if config.DEMO else _run(job))
    return job


# ---------- wishlist: books that aren't cached on TorBox ----------

def wish_link(job: dict) -> str | None:
    """The link in the alert: a small page with 'Add to TorBox' / 'Not available' buttons."""
    if not config.PUBLIC_URL:
        return None
    return f"{config.PUBLIC_URL}/hook/wish/{job['id']}?t={auth.link_token('wish:' + job['id'])}"


def get(job_id: str) -> dict | None:
    return _jobs.get(job_id)


_size = storage.size


async def _announce_wish(job: dict) -> None:
    who = job.get("requested_by") or "Someone"
    lines = [f"{who} asked for \u201c{job['title']}\u201d" + (f" by {job['author']}" if job.get("author") else "") + "."]
    lines.append("It isn't cached on TorBox, so it needs a real download.")
    facts = [x for x in ((job.get("format") or "").upper(), _size(job["size"]) if job.get("size") else "",
                         f"{job['seeders']} seeders" if job.get("seeders") else "", job.get("indexer") or "") if x]
    if facts:
        lines.append(" \u00b7 ".join(facts))
    link = wish_link(job)
    if link:
        lines.append("Tap to add it to TorBox (or say it's not available).")
    else:
        lines.append("Set PUBLIC_URL to get a one-tap link. Or add it in TorBox yourself; it's picked up automatically.")
    if job.get("hash"):
        lines.append(f"Hash: {job['hash']}")
    await notify.send(f"Book request: {job['title']}", "\n".join(lines), priority=4, tags=["books"],
                      click=link, actions=[{"action": "view", "label": "Open", "url": link}] if link else None)


def approve(job: dict, torrent_id: int | None = None) -> bool:
    """Start the download for a wished book (you said yes, or it showed up on TorBox)."""
    if job["status"] != WISHED:
        return False
    job["torrent_id"] = torrent_id
    _update(job, status="queued", progress=0.0, message="On its way")
    _start(_run_demo(job) if config.DEMO else _run(job))
    return True


def decline(job: dict) -> bool:
    if job["status"] != WISHED:
        return False
    _update(job, status=UNAVAILABLE, message="Sorry, this one isn't available right now.")
    return True


async def check_wishes() -> int:
    """Start wished books that are now cached, or that you added to TorBox yourself."""
    wished = [j for j in _jobs.values() if j["status"] == WISHED and j.get("hash")]
    if not wished:
        return 0
    started = 0
    async with httpx.AsyncClient() as client:
        cached = await torbox.check_cached(client, [j["hash"] for j in wished])
        mine = {str(t.get("hash", "")).lower(): t for t in await torbox.my_torrents(client)}
    for job in wished:
        if job["hash"] in mine:
            log.info("wished book %s is in the TorBox account now", job["title"])
            started += approve(job, int(mine[job["hash"]]["id"]))
        elif job["hash"] in cached:
            log.info("wished book %s is cached on TorBox now", job["title"])
            started += approve(job)
    return started


async def _wishes_forever() -> None:
    await asyncio.sleep(120)
    while True:
        try:
            await check_wishes()
        except Exception:
            log.exception("wishlist check failed")
        await asyncio.sleep(config.WISH_CHECK_MINUTES * 60)


def _start(coro) -> None:
    task = asyncio.create_task(coro)
    _tasks.add(task)
    task.add_done_callback(_tasks.discard)


def start_background() -> None:
    for job in _jobs.values():
        if job["status"] in ACTIVE:
            _start(_run_demo(job) if config.DEMO else _run(job))
    if not config.DEMO:
        _start(_heal_forever())
        _start(_wishes_forever())


# ---------- one request ----------

async def _run(job: dict) -> None:
    try:
        async with httpx.AsyncClient() as client:
            if not job["torrent_id"]:
                _update(job, status="adding", message="Asking TorBox for it")
                job["torrent_id"] = await _add(client, job)
                _save()
            t = await _wait_ready(client, job)
            job["torrent_name"] = t.get("name") or job["release_title"]
            if not await _download(client, job, t):
                await _link(client, job)
            await _show_in_abs(client, job)
            _update(job, status="done", progress=1.0, message="Ready in your library")
            log.info("finished %s (%s)", job["title"], job["folder"])
        if job.get("uncached"):
            await notify.send(f"Ready: {job['title']}", f"\u201c{job['title']}\u201d is in the library now.",
                              priority=2, tags=["white_check_mark"])
    except Exception as e:
        log.exception("job %s failed", job["id"])
        _update(job, status="error", message=f"Something went wrong: {e}")
        await notify.send(f"Request failed: {job['title']}", f"{e}\n\nCheck: docker logs storytime",
                          priority=4, tags=["warning"])


async def _add(client: httpx.AsyncClient, job: dict) -> int:
    torrent_file = os.path.join(_torrent_dir, job["id"] + ".torrent")
    torrent = None
    if os.path.exists(torrent_file):
        with open(torrent_file, "rb") as f:
            torrent = f.read()
    magnet = job["magnet"] or (torbox.magnet_for(job["hash"]) if job["hash"] and not torrent else None)
    try:
        return await torbox.add(client, magnet=magnet, torrent=torrent)
    except torbox.TorBoxError:
        # Already in the TorBox account (asked twice)? Reuse it.
        if job["hash"]:
            existing = await torbox.find_by_hash(client, job["hash"])
            if existing:
                return int(existing["id"])
        raise


async def _wait_ready(client: httpx.AsyncClient, job: dict) -> dict:
    started = time.time()
    while True:
        t = await torbox.get(client, job["torrent_id"])
        if t.get("download_finished") or t.get("download_present"):
            if not job.get("hash") and t.get("hash"):
                job["hash"] = str(t["hash"]).lower()
            return t
        state = str(t.get("download_state", "")).lower()
        # A real (uncached) download can sit "stalled" until a seeder shows up; give it time.
        fatal = ("error", "failed") if job.get("uncached") else ("error", "failed", "stalled (no seeds)")
        if state in fatal:
            raise torbox.TorBoxError(f"TorBox says: {state}")
        limit = UNCACHED_WAIT_LIMIT_SECONDS if job.get("uncached") else WAIT_LIMIT_SECONDS
        if time.time() - started > limit:
            raise torbox.TorBoxError(f"Gave up after {limit // 3600} hours of waiting")
        pct = float(t.get("progress") or 0)
        _update(job, status="waiting", progress=round(pct * 0.6, 3),
                message=f"TorBox is fetching it ({pct:.0%})")
        await asyncio.sleep(15)


async def _download(client: httpx.AsyncClient, job: dict, t: dict) -> bool:
    """Put the book's files on this server. False if it has to stream from TorBox instead."""
    if not config.DOWNLOAD_BOOKS:
        return False
    lib_path = job.get("lib_path") or library.book_path(job.get("author", ""), job.get("title", ""))

    def progress(p: float) -> None:
        _update(job, status="linking", progress=round(0.6 + p * 0.2, 3), message=f"Downloading it ({p:.0%})")

    progress(0)
    try:
        await download.book(client, t, job["id"], lib_path, progress)
    except Exception as e:
        log.warning("not storing %s here, linking to TorBox instead: %s", job["title"], e)
        if isinstance(e, download.NoRoom):
            await notify.send(f"{config.APP_NAME}: not enough space",
                              f"\u201c{job['title']}\u201d will stream from TorBox instead: {e}.",
                              priority=4, tags=["warning"])
        return False
    _update(job, folder=job["torrent_name"], lib_path=lib_path, progress=0.8, message="Adding it to your library")
    return True


async def _link(client: httpx.AsyncClient, job: dict) -> None:
    """Wait for the folder in the mount, then link its files into the library."""
    _update(job, status="linking", progress=0.65, message="Adding it to your library (can take up to 15 minutes)")
    started = time.time()
    while True:
        await library.refresh_listing(client)
        folder = await library.find_in_mount(job["torrent_name"])
        if folder:
            break
        if time.time() - started > MOUNT_WAIT_SECONDS:
            raise RuntimeError(f"'{job['torrent_name']}' never showed up in the TorBox mount")
        await asyncio.sleep(30)
    lib_path = await library.link_book(folder, job.get("author", ""), job.get("title", ""), job.get("lib_path"))
    _update(job, folder=folder, lib_path=lib_path, progress=0.8)


async def _show_in_abs(client: httpx.AsyncClient, job: dict) -> None:
    """Get Audiobookshelf to pick the book up, then match it."""
    lib_path = job["lib_path"]
    if not library.abs_configured():
        log.warning("ABS_TOKEN/ABS_LIBRARY_ID not set: Audiobookshelf will only find it on its next scheduled scan")
        return

    # For a linked book, one scan reads every new file through the TorBox mount, which can take
    # minutes for a big single MP3. Ask again only every few minutes; asking sooner just gets
    # "Already scanning". Files stored here are read in seconds.
    stored = await asyncio.to_thread(library.stored_here, lib_path)
    rescan, poll = (60, 5) if stored else (ABS_RESCAN_SECONDS, 20)
    started = time.time()
    last_scan = 0.0
    item = None
    while not item:
        if time.time() - last_scan > rescan:
            await library.scan(client)
            last_scan = time.time()
        await asyncio.sleep(poll)
        item = await library.find_item(client, lib_path)
        if not item and time.time() - started > ABS_WAIT_SECONDS:
            raise RuntimeError("Audiobookshelf couldn't add it (it may not have been able to read the files)")
    _update(job, abs_item_id=item["id"], progress=0.9, message="Finding the cover")
    try:
        await library.quick_match(client, item["id"], job.get("title", ""), job.get("author", ""))
    except httpx.HTTPError as e:
        log.warning("quick match failed for %s (book is still in the library): %s", job["title"], e)


# ---------- keeping books available ----------

async def _heal_forever() -> None:
    await asyncio.sleep(60)
    while True:
        try:
            await heal_once()
        except Exception:
            log.exception("library check failed")
        await asyncio.sleep(config.HEAL_INTERVAL_HOURS * 3600)


async def relink_all() -> int:
    """Make sure every finished book has its folder of links in the library.

    Covers books requested before the library folder existed, and books whose links
    were lost. Same path as before, so Audiobookshelf keeps her progress. Returns how many
    books got a new library path (ones Audiobookshelf hasn't seen yet)."""
    count = 0
    for job in [j for j in _jobs.values() if j["status"] == "done" and j.get("folder")]:
        if job.get("lib_path") and await asyncio.to_thread(library.stored_here, job["lib_path"]):
            continue  # it's on this server. If you delete it to save space, it's linked again here.
        entry = await library.find_in_mount(job.get("torrent_name") or job["folder"])
        if not entry:
            continue  # not on TorBox right now; heal_once re-adds it
        try:
            lib_path = await library.link_book(entry, job.get("author", ""), job.get("title", ""), job.get("lib_path"))
        except Exception as e:
            log.warning("couldn't link %s into the library: %s", job.get("title"), e)
            continue
        if job.get("lib_path") != lib_path:
            count += 1
        if job.get("lib_path") != lib_path or job.get("folder") != entry:
            job["lib_path"], job["folder"] = lib_path, entry
            _save()
    return count


async def heal_once() -> int:
    """Re-add finished books that are no longer in the TorBox account. Returns how many."""
    finished = [j for j in _jobs.values() if j["status"] == "done" and j.get("hash")]
    if not finished:
        return 0
    async with httpx.AsyncClient() as client:
        if await relink_all() and library.abs_configured():
            try:
                await library.scan(client)
            except httpx.HTTPError as e:
                log.warning("Audiobookshelf scan after linking failed: %s", e)
        present = {str(t.get("hash", "")).lower() for t in await torbox.my_torrents(client)}
        if not present:
            # An empty list is far more likely an API hiccup than every book vanishing.
            log.warning("TorBox returned no downloads; skipping this check")
            return 0
        missing = [j for j in finished if j["hash"] not in present]
        for job in missing:
            try:
                job["torrent_id"] = await torbox.add(client, magnet=torbox.magnet_for(job["hash"]), torrent=None)
                _save()
                log.info("re-added %s (it had disappeared from TorBox)", job["title"])
            except Exception as e:
                log.error("couldn't re-add %s: %s", job["title"], e)
        if missing:
            await asyncio.sleep(120)
            await library.refresh_listing(client)
            await relink_all()
            try:
                await library.scan(client)
            except httpx.HTTPError as e:
                log.warning("Audiobookshelf scan after re-add failed: %s", e)
    return len(missing)


# ---------- demo ----------

async def _run_demo(job: dict) -> None:
    steps = [("adding", "Asking TorBox for it", 0.05)] + \
            [("waiting", "TorBox is fetching it", p) for p in (0.25, 0.5)] + \
            [("linking", "Adding it to your library", p) for p in (0.7, 0.9)]
    for status, message, progress in steps:
        _update(job, status=status, message=message, progress=progress)
        await asyncio.sleep(2)
    _update(job, status="done", progress=1.0, message="Ready in your library (demo)")
