"""Turning messy release names into something a person can read and group."""
import re

_BRACKETS = re.compile(r"\[[^\]]*\]|\([^)]*\)|\{[^}]*\}")
_CUT_AFTER = re.compile(r"\b(read by|narrated by|narr\.?|unabridged|abridged)\b.*$", re.I)
_JUNK = re.compile(
    r"\b(audiobooks?|audio ?book|m4b|mp3|m4a|aac|flac|opus|ogg|retail|chaptered|"
    r"\d+\s?k(bps)?|\d+(\.\d+)?\s?(mb|gb)|(19|20)\d{2}|v\d+|repack|complete)\b",
    re.I,
)
_WORD = re.compile(r"[a-z0-9]+")
_STOP = {"the", "a", "an", "of", "and", "by", "book", "vol", "volume", "series"}


def clean(release_title: str) -> str:
    t = release_title
    if " " not in t:
        t = re.sub(r"[._]", " ", t)
    t = t.replace("_", " ")
    t = _BRACKETS.sub(" ", t)
    t = _CUT_AFTER.sub(" ", t)
    t = _JUNK.sub(" ", t)
    t = re.sub(r"\s+", " ", t)
    t = re.sub(r"(\s*[-–:|,]\s*)+$", "", t).strip(" -–:|,.")
    t = re.sub(r"\s*[-–]\s*[-–]\s*", " - ", t)
    return t or release_title.strip()


def words(text: str) -> set:
    return {w for w in _WORD.findall(text.lower()) if w not in _STOP}


def group_key(release_title: str) -> str:
    """Same key for 'Author - Title' and 'Title - Author'."""
    return " ".join(sorted(words(clean(release_title))))


def overlap(needle: str, haystack: str) -> float:
    """Share of the needle's words that appear in the haystack (0..1)."""
    n = words(needle)
    if not n:
        return 0.0
    return len(n & words(haystack)) / len(n)


def audio_format(release_title: str) -> str:
    t = release_title.lower()
    for fmt in ("m4b", "mp3", "flac", "m4a", "opus"):
        if fmt in t:
            return fmt
    return ""


_UNSAFE = re.compile(r'[<>:"/\\|?*\x00-\x1f]')


def safe_name(name: str, fallback: str = "Unknown") -> str:
    name = _UNSAFE.sub("", name).strip().strip(".")
    return name[:150] or fallback
