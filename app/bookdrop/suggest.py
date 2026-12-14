"""Spelling help: real book titles and authors for what she typed, from Apple Books.

Apple's audiobook search copes well with typos ("harry poter", "the housmaid",
"court of thrones and roses"). When every word is off, it finds nothing, so we
retry with fewer words.
"""
import logging
import re
import time
from difflib import SequenceMatcher

import httpx

log = logging.getLogger("bookdrop.suggest")

_cache: dict[str, tuple[float, list[dict]]] = {}
CACHE_SECONDS = 24 * 3600

# Apple listings that aren't the book itself.
_SKIP = re.compile(r"\b(summary|study guide|analysis|workbook|sparknotes|cliffsnotes|book club kit|"
                   r"spanish edition|edici[oó]n|version fran|deutsche|italian edition)\b", re.I)
# Noise in Apple titles: "(Unabridged)", "[Dramatized Adaptation]", "(1 of 2)", "A Novel".
_NOISE = re.compile(r"\s*[\(\[][^\)\]]*[\)\]]")


def norm(s: str) -> str:
    return " ".join(re.sub(r"[^a-z0-9 ]+", " ", s.lower()).split())


def similarity(a: str, b: str) -> float:
    return SequenceMatcher(None, norm(a), norm(b)).ratio()


def relevance(q: str, book: dict) -> float:
    """How much what she typed looks like this book's title, the start of it, or its author."""
    title, author = book["title"], book.get("author", "")
    start = " ".join(title.split()[: len(q.split())])
    return max(similarity(q, title), similarity(q, start), similarity(q, author),
               similarity(q, f"{title} {author}"))


def short_title(title: str) -> str:
    """'Where the Crawdads Sing: Reese's Book Club (Unabridged)' -> 'Where the Crawdads Sing'."""
    t = _NOISE.sub("", title or "").strip()
    t = re.split(r":\s+|\s+-\s+", t, maxsplit=1)[0].strip()
    return re.sub(r",?\s+a novel$", "", t, flags=re.I).strip()


async def _apple(client: httpx.AsyncClient, term: str) -> list[dict]:
    r = await client.get(
        "https://itunes.apple.com/search",
        params={"term": term, "media": "audiobook", "entity": "audiobook", "limit": 15, "country": "US"},
        timeout=15,
    )
    r.raise_for_status()
    out = []
    for item in r.json().get("results", []):
        raw = item.get("collectionName") or ""
        if not raw or _SKIP.search(raw):
            continue
        art = item.get("artworkUrl100") or item.get("artworkUrl60") or ""
        out.append({
            "title": short_title(raw),
            "author": item.get("artistName", ""),
            "cover": art.replace("100x100bb", "300x300bb").replace("60x60bb", "300x300bb"),
        })
    return out


def _attempts(q: str) -> list[str]:
    """The full query, then shorter versions of it for when every word is misspelled."""
    words = q.split()
    tries = [q]
    for n in range(len(words) - 1, 1, -1):  # drop words from the end, down to two
        tries.append(" ".join(words[:n]))
    return tries[:4]


async def suggest(client: httpx.AsyncClient, q: str, limit: int = 6) -> list[dict]:
    """Up to `limit` distinct books matching what she typed, best first."""
    key = norm(q)
    if not key:
        return []
    hit = _cache.get(key)
    if hit and time.time() - hit[0] < CACHE_SECONDS:
        return hit[1][:limit]
    books: list[dict] = []
    for term in _attempts(q):
        try:
            books = await _apple(client, term)
        except httpx.HTTPError as e:
            log.info("suggestions failed for %r: %s", term, e)
            return []
        if books:
            break
    seen, unique = set(), []
    for i, b in enumerate(books):
        k = norm(b["title"])
        # Apple pads results with loosely related books; keep its top pick plus real look-alikes.
        if k and k not in seen and (i == 0 or relevance(q, b) >= 0.5):
            seen.add(k)
            unique.append(b)
    _cache[key] = (time.time(), unique)
    if len(_cache) > 500:
        _cache.pop(next(iter(_cache)))
    return unique[:limit]


def correction(q: str, books: list[dict]) -> str | None:
    """What she most likely meant: a title, or an author's name if she typed an author.

    None when what she typed already matches, or nothing is close enough to be a safe guess.
    """
    if not books:
        return None
    top = books[0]
    words = top["title"].split()
    n = len(q.split())
    candidates = [top["title"]]
    if n < len(words):
        # "harry poter" -> "Harry Potter", not one particular Harry Potter book
        candidates.append(" ".join(words[:n]))
    if top["author"]:
        # "fourth wing rebeca yaros" -> "Fourth Wing Rebecca Yarros"
        candidates.append(f"{top['title']} {top['author']}")
    # "sara j mass" -> "Sarah J. Maas"; check every author in the list, not just the first book's
    for b in books[:5]:
        if b["author"] and b["author"] not in candidates:
            candidates.append(b["author"])
    best = max(candidates, key=lambda c: similarity(q, c))
    if norm(best) == norm(q):
        return None
    if similarity(q, best) >= 0.6:
        return best
    # Nothing typed resembles a title or author closely (e.g. extra words); go with the top book.
    return top["title"] if norm(top["title"]) != norm(q) else None
