"""Info-hash helpers: from magnet links and from .torrent files."""
import base64
import hashlib
import re

_BTIH = re.compile(r"urn:btih:([A-Za-z0-9]+)", re.I)


def hash_from_magnet(magnet: str | None) -> str | None:
    if not magnet:
        return None
    m = _BTIH.search(magnet)
    if not m:
        return None
    h = m.group(1)
    if len(h) == 40:
        return h.lower()
    if len(h) == 32:
        try:
            return base64.b32decode(h.upper()).hex()
        except Exception:
            return None
    return None


def _bencode_end(data: bytes, i: int) -> int:
    """Index just past the bencoded value starting at i."""
    c = data[i:i + 1]
    if c == b"i":
        return data.index(b"e", i) + 1
    if c in (b"l", b"d"):
        i += 1
        while data[i:i + 1] != b"e":
            i = _bencode_end(data, i)
        return i + 1
    colon = data.index(b":", i)
    return colon + 1 + int(data[i:colon])


def hash_from_torrent(data: bytes) -> str | None:
    """SHA1 of the raw bencoded 'info' dict."""
    try:
        if data[:1] != b"d":
            return None
        i = 1
        while data[i:i + 1] != b"e":
            key_end = _bencode_end(data, i)
            key = data[data.index(b":", i) + 1:key_end]
            value_end = _bencode_end(data, key_end)
            if key == b"info":
                return hashlib.sha1(data[key_end:value_end]).hexdigest()
            i = value_end
    except (ValueError, IndexError, RecursionError):
        return None
    return None
