"""Nightly backup of the app-data folder: her listening progress (Audiobookshelf), the request
list, Prowlarr's setup. Audiobook files aren't included, only links to TorBox.

Databases are copied with SQLite's own backup, so a copy taken while Audiobookshelf is
running is still consistent. Archives: BACKUP_DIR/storytime-YYYY-MM-DD-HHMM.tar.gz, newest
BACKUP_KEEP kept.
"""
import asyncio
import datetime as dt
import glob
import logging
import os
import sqlite3
import tarfile
import tempfile
import time

from . import config, notify

log = logging.getLogger("bookdrop.backup")

# Folders not worth backing up (rebuildable, or caches), relative to the app-data folder.
SKIP_DIRS = {
    "library/.incoming",
    "rclone-cache",
    "audiobookshelf/metadata/cache",
    "audiobookshelf/metadata/logs",
    "audiobookshelf/metadata/backups",
    "audiobookshelf/metadata/streams",
    "prowlarr/logs",
    "prowlarr/Backups",
    "prowlarr/asp",  # regenerated on start; signs Prowlarr's login cookies only
}
SKIP_FILES = {"logs.db", "logs.db-wal", "logs.db-shm"}
DB_EXT = (".sqlite", ".sqlite3", ".db")
PREFIX = "storytime-"


def enabled() -> bool:
    return config.BACKUP_ENABLED and os.path.isdir(config.BACKUP_SOURCE) and os.path.isdir(config.BACKUP_DIR)


def _is_db(name: str) -> bool:
    return name.endswith(DB_EXT)


def _copy_db(src: str, dest: str) -> None:
    con = sqlite3.connect(src, timeout=30)
    try:
        out = sqlite3.connect(dest)
        with out:
            con.backup(out)
        out.close()
    finally:
        con.close()


def make_backup() -> str:
    """Write one archive; returns its path. Raises on failure (nothing half-written is left)."""
    src, dest_dir = config.BACKUP_SOURCE, config.BACKUP_DIR
    stamp = dt.datetime.now().strftime("%Y-%m-%d-%H%M")
    final = os.path.join(dest_dir, f"{PREFIX}{stamp}.tar.gz")
    partial = final + ".partial"
    dest_real = os.path.realpath(dest_dir)
    try:
        with tempfile.TemporaryDirectory() as tmp, tarfile.open(partial, "w:gz") as tar:
            for root, dirs, files in os.walk(src):
                rel_root = os.path.relpath(root, src).replace(os.sep, "/")
                rel_root = "" if rel_root == "." else rel_root
                dirs[:] = sorted(
                    d for d in dirs
                    if f"{rel_root}/{d}".lstrip("/") not in SKIP_DIRS
                    and os.path.realpath(os.path.join(root, d)) != dest_real  # never back up the backups
                )
                dbs = {f for f in files if _is_db(f)}
                for name in sorted(files):
                    if name in SKIP_FILES or name.endswith(".partial"):
                        continue
                    # -wal / -shm / -journal belong to a database that's copied whole below
                    if any(name.startswith(db) and name != db for db in dbs):
                        continue
                    path = os.path.join(root, name)
                    if rel_root.split("/")[0] == "library" and not os.path.islink(path):
                        continue  # audiobooks stored here are far too big to copy every night
                    arc = f"{rel_root}/{name}".lstrip("/")
                    if name in dbs and not os.path.islink(path):
                        copy = os.path.join(tmp, "db.copy")
                        try:
                            _copy_db(path, copy)
                            tar.add(copy, arcname=arc)
                        except sqlite3.DatabaseError:
                            tar.add(path, arcname=arc)  # a ".db" that isn't SQLite: copy as is
                        finally:
                            if os.path.exists(copy):
                                os.remove(copy)
                    else:
                        tar.add(path, arcname=arc, recursive=False)  # links stay links
        os.replace(partial, final)
    except BaseException:
        if os.path.exists(partial):
            os.remove(partial)
        raise
    _prune()
    return final


def _prune() -> None:
    archives = sorted(glob.glob(os.path.join(config.BACKUP_DIR, f"{PREFIX}*.tar.gz")))
    for old in archives[:-config.BACKUP_KEEP] if config.BACKUP_KEEP > 0 else []:
        os.remove(old)
        log.info("removed old backup %s", os.path.basename(old))


def latest() -> float:
    """When the newest backup was made (0 if none)."""
    archives = glob.glob(os.path.join(config.BACKUP_DIR, f"{PREFIX}*.tar.gz"))
    return max((os.path.getmtime(a) for a in archives), default=0.0)


async def backup_once() -> bool:
    started = time.time()
    try:
        path = await asyncio.to_thread(make_backup)
    except Exception as e:
        log.exception("backup failed")
        await notify.send(f"{config.APP_NAME}: backup failed", f"{type(e).__name__}: {e}",
                          priority=4, tags=["floppy_disk", "warning"])
        return False
    size = os.path.getsize(path) / 1e6
    log.info("backup written: %s (%.1f MB in %.0fs)", path, size, time.time() - started)
    return True


def _seconds_until(hour: int) -> float:
    now = dt.datetime.now()
    nxt = now.replace(hour=hour % 24, minute=0, second=0, microsecond=0)
    if nxt <= now:
        nxt += dt.timedelta(days=1)
    return (nxt - now).total_seconds()


async def run_forever() -> None:
    # Missed last night's (e.g. the server was off)? Do one soon after start.
    if time.time() - latest() > 26 * 3600:
        await asyncio.sleep(600)
        await backup_once()
    while True:
        await asyncio.sleep(_seconds_until(config.BACKUP_HOUR))
        await backup_once()
