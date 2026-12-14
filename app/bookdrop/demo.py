"""Sample results so the site can be tried before Prowlarr and TorBox are set up."""
import hashlib

from .titles import overlap

_SAMPLES = [
    ("Jane Austen - Pride and Prejudice [Unabridged] 64kbps M4B", True, 41),
    ("Pride and Prejudice - Jane Austen (read by Rosamund Pike) MP3", True, 12),
    ("Mary Shelley - Frankenstein (1818) [M4B]", True, 23),
    ("Louisa May Alcott - Little Women Unabridged MP3", True, 9),
    ("Arthur Conan Doyle - The Adventures of Sherlock Holmes M4B", True, 30),
    ("Charlotte Bronte - Jane Eyre [2016] 128k mp3", False, 3),
    ("F. Scott Fitzgerald - The Great Gatsby M4B", True, 55),
    ("Bram Stoker - Dracula Unabridged 64k", False, 1),
]


def search(query: str) -> list[dict]:
    out = []
    for title, cached, seeders in _SAMPLES:
        if overlap(query, title) < 0.5 and query.lower() not in ("demo", "all"):
            continue
        h = hashlib.sha1(title.encode()).hexdigest()
        out.append({"id": h[:16], "title": title, "size": 300_000_000, "seeders": seeders,
                    "indexer": "Demo", "hash": h, "magnet": None, "download_url": None, "cached": cached})
    return out
