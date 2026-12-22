"""All settings come from environment variables (see .env.example)."""
import os


def _env(name: str, default: str = "") -> str:
    value = os.getenv(name)
    return value.strip() if value and value.strip() else default


def _flag(name: str, default: bool = False) -> bool:
    return _env(name, "true" if default else "false").lower() in ("1", "true", "yes", "on")


APP_NAME = _env("APP_NAME", "Story Time")

PROWLARR_URL = _env("PROWLARR_URL").rstrip("/")
PROWLARR_API_KEY = _env("PROWLARR_API_KEY")
# 3030 = Audio/Audiobook. Comma separated. Leave empty to search every category.
PROWLARR_CATEGORIES = [c for c in _env("PROWLARR_CATEGORIES", "3030").split(",") if c.strip()]
# Optional: only search these Prowlarr indexer ids (comma separated).
PROWLARR_INDEXER_IDS = [i for i in _env("PROWLARR_INDEXER_IDS").split(",") if i.strip()]

# Built-in AudiobookBay search (Prowlarr dropped its AudiobookBay indexer).
ABB_ENABLED = _flag("ABB_ENABLED", True)
# The site moves between domains now and then; change this if searches start failing.
ABB_URL = _env("ABB_URL", "https://audiobookbay.lu").rstrip("/")
ABB_PAGES = int(_env("ABB_PAGES", "1"))
ABB_MAX_RESULTS = int(_env("ABB_MAX_RESULTS", "10"))
# Send only AudiobookBay traffic through this proxy (the VPN container), e.g. http://storytime-vpn:8888
ABB_PROXY = _env("ABB_PROXY", "")
# The VPN container's control address, used to move to another server when AudiobookBay blocks this
# one, and how many times a day it may do that (0 = never).
VPN_CONTROL_URL = _env("VPN_CONTROL_URL").rstrip("/")
VPN_MAX_SWITCHES = int(_env("VPN_MAX_SWITCHES", "3"))
# How often to load AudiobookBay just to check it works, if no search has: normally, and after a failure.
ABB_CHECK_HOURS = float(_env("ABB_CHECK_HOURS", "6"))
ABB_RETRY_HOURS = float(_env("ABB_RETRY_HOURS", "1"))

TORBOX_API_KEY = _env("TORBOX_API_KEY")
TORBOX_BASE = _env("TORBOX_BASE", "https://api.torbox.app/v1/api").rstrip("/")

# Show books that are NOT cached on TorBox too (they take longer and may never finish).
ALLOW_UNCACHED = _flag("ALLOW_UNCACHED", False)

TORBOX_WEBDAV_URL = _env("TORBOX_WEBDAV_URL", "https://webdav.torbox.app").rstrip("/")
# Where the rclone TorBox mount is visible inside this container (read only). Audiobookshelf
# must see the mount at this same path, because the library links point here.
TORBOX_MOUNT_DIR = _env("TORBOX_MOUNT_DIR", "/torbox")
# Audiobookshelf's library: Author/Title folders holding links to the requested books' files
# on the mount. Only requested books appear, not everything else in the TorBox account.
LIBRARY_DIR = _env("LIBRARY_DIR", "/library")
# rclone's remote-control address, used to refresh the mount's folder listing right away.
RCLONE_RC_URL = _env("RCLONE_RC_URL").rstrip("/")
# How often to check that every requested book is still on TorBox (and re-add it if not).
HEAL_INTERVAL_HOURS = float(_env("HEAL_INTERVAL_HOURS", "6"))

DATA_DIR = _env("DATA_DIR", "/data")

# Audiobookshelf: scanned after each new book, then the book is matched for cover/title/author.
# Its library folder must be the root of the TorBox mount.
ABS_URL = _env("ABS_URL").rstrip("/")
ABS_TOKEN = _env("ABS_TOKEN")
ABS_LIBRARY_ID = _env("ABS_LIBRARY_ID")

# Sign-in. Google wins if both are set; with neither, the site is open.
APP_PASSWORD = _env("APP_PASSWORD")
GOOGLE_CLIENT_ID = _env("GOOGLE_CLIENT_ID")
GOOGLE_CLIENT_SECRET = _env("GOOGLE_CLIENT_SECRET")
# Only these Google accounts may sign in (comma separated).
ALLOWED_EMAILS = {e.strip().lower() for e in _env("ALLOWED_EMAILS").split(",") if e.strip()}
# The address people type to reach the site, e.g. https://books.example.com (no trailing slash).
PUBLIC_URL = _env("PUBLIC_URL").rstrip("/")

AUTH_MODE = "google" if GOOGLE_CLIENT_ID else "password" if APP_PASSWORD else "none"

# Demo mode: fake search results and downloads, for trying the UI without Prowlarr/TorBox.
PROWLARR_READY = bool(PROWLARR_URL and PROWLARR_API_KEY)
DEMO = _flag("DEMO_MODE", False) or not TORBOX_API_KEY or not (PROWLARR_READY or ABB_ENABLED)

# ---- Alerts to your phone (ntfy) ----
# Install the ntfy app, subscribe to a hard-to-guess topic name, and put that name here.
NTFY_URL = _env("NTFY_URL", "https://ntfy.sh").rstrip("/")
NTFY_TOPIC = _env("NTFY_TOPIC")
NTFY_TOKEN = _env("NTFY_TOKEN")  # only for a protected topic or your own ntfy server
HEALTH_INTERVAL_MINUTES = float(_env("HEALTH_INTERVAL_MINUTES", "10"))
WISH_CHECK_MINUTES = float(_env("WISH_CHECK_MINUTES", "30"))

# ---- Storing books on this server ----
# Download requested books into the library. false = only link to them on TorBox, using no space.
DOWNLOAD_BOOKS = _flag("DOWNLOAD_BOOKS", True)
# Always leave this much of the disk free; books that don't fit are linked instead.
MIN_FREE_GB = float(_env("MIN_FREE_GB", "10"))
# Day of the month for the storage alert (0 = never).
STORAGE_REPORT_DAY = min(int(_env("STORAGE_REPORT_DAY", "1")), 28)

# ---- Nightly backups (off unless BACKUP_ENABLED=true) ----
BACKUP_ENABLED = _flag("BACKUP_ENABLED", False)
# The whole app-data folder is mounted at BACKUP_SOURCE; archives go to BACKUP_DIR.
BACKUP_SOURCE = _env("BACKUP_SOURCE", "/appdata")
BACKUP_DIR = _env("BACKUP_DIR", "/backups")
BACKUP_KEEP = int(_env("BACKUP_KEEP", "14"))
BACKUP_HOUR = int(_env("BACKUP_HOUR", "3"))
