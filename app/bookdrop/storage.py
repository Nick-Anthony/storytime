"""Disk space on the server: is there room for a book, and a monthly alert with how full it is."""
import asyncio
import datetime as dt
import json
import logging
import os
import shutil
import time

from . import config, notify

log = logging.getLogger("bookdrop.storage")

INCOMING = ".incoming"  # half-downloaded books, inside the library folder; Audiobookshelf skips dot folders
REPORT_HOUR = 9
_state = os.path.join(config.DATA_DIR, "storage.json")


def size(b: float) -> str:
    return f"{b / 1e9:.1f} GB" if b >= 1e9 else f"{b / 1e6:.0f} MB"


def disk() -> tuple[int, int]:
    """(free, total) bytes on the disk that holds the library."""
    u = shutil.disk_usage(config.LIBRARY_DIR)
    return u.free, u.total


def has_room(needed: int) -> bool:
    return disk()[0] - needed >= config.MIN_FREE_GB * 1e9


def books() -> dict[str, int]:
    """Bytes stored here per book ("Author/Title"). Links to TorBox take no space and don't count."""
    found: dict[str, int] = {}
    for root, dirs, files in os.walk(config.LIBRARY_DIR):
        dirs[:] = [d for d in dirs if not d.startswith(".")]
        book = "/".join(os.path.relpath(root, config.LIBRARY_DIR).split(os.sep)[:2])
        for name in files:
            path = os.path.join(root, name)
            try:
                if not os.path.islink(path):
                    found[book] = found.get(book, 0) + os.path.getsize(path)
            except OSError:
                continue
    return found


def _load() -> dict:
    try:
        with open(_state, encoding="utf-8") as f:
            return json.load(f)
    except (OSError, ValueError):
        return {}


def report(last: dict) -> tuple[str, str, dict]:
    """(title, message, what to remember for next month)."""
    free, total = disk()
    stored = books()
    used = sum(stored.values())
    lines = [f"{size(free)} free of {size(total)} ({free / total:.0%} free).",
             f"{len(stored)} audiobook{'' if len(stored) == 1 else 's'} stored here, using {size(used)}."]
    if "free" in last:
        change = last["free"] - free
        if abs(change) >= 1e8:
            lines.append(f"{size(abs(change))} {'less' if change > 0 else 'more'} free than last time.")
    spare = free - config.MIN_FREE_GB * 1e9
    if spare <= 0:
        lines.append("Too full to download more: new books stream from TorBox until you free some space.")
    elif stored:
        lines.append(f"Room for about {int(spare / (used / len(stored)))} more.")
    if stored:
        biggest = sorted(stored.items(), key=lambda b: b[1], reverse=True)[:3]
        lines.append("Biggest: " + ", ".join(f"{b.split('/')[-1]} ({size(s)})" for b, s in biggest))
    return f"{config.APP_NAME}: {size(free)} free", "\n".join(lines), {"free": free}


def due(now: dt.datetime, last: dict) -> bool:
    return (last.get("month") != now.strftime("%Y-%m") and now.day >= config.STORAGE_REPORT_DAY
            and now.hour >= REPORT_HOUR)


async def report_if_due() -> bool:
    now, last = dt.datetime.now(), _load()
    if not due(now, last):
        return False
    title, message, state = await asyncio.to_thread(report, last)
    low = not has_room(0)
    if not await notify.send(title, message, priority=4 if low else 3, tags=["warning" if low else "floppy_disk"]):
        return False  # not delivered: try again in an hour
    tmp = _state + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump({**state, "month": now.strftime("%Y-%m"), "sent": time.time()}, f)
    os.replace(tmp, _state)
    return True


async def run_forever() -> None:
    await asyncio.sleep(60)
    while True:
        try:
            await report_if_due()
        except Exception:
            log.exception("storage report failed")
        await asyncio.sleep(3600)
