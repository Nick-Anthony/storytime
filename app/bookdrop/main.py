"""Web server: the page, search, covers, requests."""
import asyncio
import html
import logging
import os
import secrets
from collections import OrderedDict
from contextlib import asynccontextmanager

import httpx
from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import FileResponse, HTMLResponse, JSONResponse, RedirectResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel

from . import abb, auth, backup, config, covers, demo, health, jobs, library, notify, prowlarr, storage, suggest, torbox
from .titles import audio_format, clean, group_key, overlap

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
# httpx logs every request's full address, and some carry API keys (Prowlarr download links). Keep them out.
logging.getLogger("httpx").setLevel(logging.WARNING)
log = logging.getLogger("bookdrop")

STATIC = os.path.join(os.path.dirname(__file__), "static")
http: httpx.AsyncClient

# Search results live here (server side) so API keys in download links never reach the browser.
_releases: "OrderedDict[str, dict]" = OrderedDict()


def _remember(rel: dict) -> None:
    _releases[rel["id"]] = rel
    _releases.move_to_end(rel["id"])
    while len(_releases) > 2000:
        _releases.popitem(last=False)


def _secret() -> str:
    path = os.path.join(config.DATA_DIR, "secret")
    if not os.path.exists(path):
        with open(path, "w") as f:
            f.write(secrets.token_hex(32))
    with open(path) as f:
        return f.read().strip()


@asynccontextmanager
async def lifespan(_app: FastAPI):
    global http
    os.makedirs(config.DATA_DIR, exist_ok=True)
    auth.init(_secret())
    covers.load()
    abb.load()
    jobs.load()
    http = httpx.AsyncClient(headers={"User-Agent": "bookdrop-homelab/1.0"})
    jobs.start_background()
    _tasks = []
    if not config.DEMO:
        _tasks.append(asyncio.create_task(health.run_forever()))
    if not config.DEMO and notify.enabled() and config.STORAGE_REPORT_DAY > 0:
        _tasks.append(asyncio.create_task(storage.run_forever()))
    if backup.enabled():
        _tasks.append(asyncio.create_task(backup.run_forever()))
    if not notify.enabled():
        log.warning("NTFY_TOPIC not set: no alerts for problems or book requests (they're only logged)")
    if config.DEMO:
        log.warning("DEMO MODE: Prowlarr/TorBox not configured, showing sample books")
    else:
        if not await library.mount_ok():
            log.error("TorBox mount not found at %s: books can't reach Audiobookshelf", config.TORBOX_MOUNT_DIR)
        if not library.abs_configured():
            log.warning("ABS_TOKEN / ABS_LIBRARY_ID not set: new books wait for Audiobookshelf's own scans")
    yield
    for t in _tasks:
        t.cancel()
    await http.aclose()


app = FastAPI(lifespan=lifespan, docs_url=None, redoc_url=None)
app.include_router(auth.router)

OPEN_PATHS = {"/api/info", "/api/login", "/api/logout"}


@app.middleware("http")
async def sign_in_gate(request: Request, call_next):
    path = request.url.path
    if path.startswith("/api/") and path not in OPEN_PATHS and auth.current_user(request) is None:
        return JSONResponse({"detail": "login"}, status_code=401)
    return await call_next(request)


@app.get("/api/info")
async def info(request: Request):
    user = auth.current_user(request)
    return {
        "name": config.APP_NAME,
        "demo": config.DEMO,
        "auth": config.AUTH_MODE,
        "needs_login": user is None,
        "user": {"email": user.get("email", ""), "name": user.get("name", "")} if user else None,
        "allow_uncached": config.ALLOW_UNCACHED,
    }


def _rank(rel: dict) -> tuple:
    return (rel["cached"], rel["format"] == "m4b", rel["seeders"])


def _public(rel: dict) -> dict:
    return {k: rel[k] for k in ("id", "title", "size", "seeders", "indexer", "format", "cached")}


async def _search_sources(q: str) -> list[dict]:
    """Ask Prowlarr and AudiobookBay at the same time; one failing doesn't sink the other."""
    names, tasks = [], []
    if config.PROWLARR_READY:
        names.append("Prowlarr")
        tasks.append(prowlarr.search(http, q))
    if config.ABB_ENABLED:
        names.append("AudiobookBay")
        tasks.append(abb.search(http, q))
    releases, failures = [], 0
    for name, result in zip(names, await asyncio.gather(*tasks, return_exceptions=True)):
        if isinstance(result, Exception):
            failures += 1
            log.error("%s search failed: %s", name, str(result) or type(result).__name__)
        else:
            log.info("%s: %d results for %r", name, len(result), q)
            releases += result
    if tasks and failures == len(tasks):
        raise HTTPException(502, "Search isn't working right now. Try again in a minute.")
    return releases


@app.get("/api/suggest")
async def suggestions(q: str):
    """Real book titles for what she's typing, for the list under the search box."""
    q = q.strip()
    if len(q) < 3:
        return {"books": []}
    return {"books": await suggest.suggest(http, q)}


@app.get("/api/search")
async def search(q: str, exact: bool = False):
    q = q.strip()
    if len(q) < 2:
        raise HTTPException(400, "Type a little more")
    result = await _run_search(q)
    if exact or result["ready"] or result["other_count"]:
        return result
    # Nothing at all: probably a typo. Search again for what she most likely meant.
    books = await suggest.suggest(http, q)
    fixed = suggest.correction(q, books)
    if fixed:
        log.info("no results for %r, trying %r", q, fixed)
        retry = await _run_search(fixed)
        if retry["ready"] or retry["other_count"]:
            retry["corrected"] = fixed
            return retry
    # Still nothing: offer the closest real titles to tap on (not ones already tried).
    tried = {suggest.norm(q), suggest.norm(fixed or "")}
    result["suggestions"] = [{"title": b["title"], "author": b["author"]}
                             for b in books if suggest.norm(b["title"]) not in tried][:4]
    return result


async def _run_search(q: str) -> dict:
    if config.DEMO:
        releases = demo.search(q)
    else:
        releases = await _search_sources(q)
        seen, unique = set(), []
        for rel in releases:
            key = rel["hash"] or rel["id"]
            if key not in seen:
                seen.add(key)
                unique.append(rel)
        releases = unique
        await prowlarr.fill_missing_hashes(http, releases)
        try:
            cached = await torbox.check_cached(http, [r["hash"] for r in releases if r["hash"]])
        except (httpx.HTTPError, torbox.TorBoxError) as e:
            log.error("TorBox cache check failed: %s", e)
            raise HTTPException(502, "Couldn't reach TorBox. Try again in a minute.")
        for rel in releases:
            rel["cached"] = bool(rel["hash"]) and rel["hash"] in cached

    groups: dict[str, dict] = {}
    for rel in releases:
        rel.setdefault("cached", False)
        rel["format"] = rel.get("format") or audio_format(rel["title"])
        _remember(rel)
        key = group_key(rel["title"]) or rel["id"]
        groups.setdefault(key, {"key": key, "releases": []})["releases"].append(rel)

    ready, other = [], []
    for g in groups.values():
        rels = sorted(g["releases"], key=_rank, reverse=True)
        best = rels[0]
        card = {
            "name": clean(best["title"]),
            "release_title": best["title"],
            "cover": next((r["cover"] for r in rels if r.get("cover")), ""),
            "cached": best["cached"],
            "relevance": overlap(q, best["title"]),
            "best": _public(best),
            "others": [_public(r) for r in rels[1:] if r["cached"] == best["cached"]][:5],
        }
        (ready if best["cached"] else other).append(card)

    order = lambda c: (c["relevance"], c["best"]["format"] == "m4b", c["best"]["seeders"])  # noqa: E731
    ready.sort(key=order, reverse=True)
    other.sort(key=order, reverse=True)
    return {
        "ready": ready[:40],
        "other": other[:10],
        "other_count": len(other),
    }


@app.get("/api/meta")
async def meta(title: str):
    return await covers.lookup(http, title)


class GetBook(BaseModel):
    release_id: str
    title: str = ""
    author: str = ""
    cover: str = ""


@app.post("/api/get")
async def get_book(body: GetBook, request: Request):
    rel = _releases.get(body.release_id)
    if not rel:
        raise HTTPException(410, "That search is too old. Please search again.")
    # Not cached on TorBox: put it on the wishlist and alert you, unless uncached downloads are allowed.
    wish = not rel.get("cached") and not config.ALLOW_UNCACHED
    existing = jobs.find_by_hash(rel.get("hash"))
    if existing and existing["status"] != jobs.UNAVAILABLE:  # asked before: show it in "My books" again
        jobs.unhide(existing)
        return jobs.public(existing)

    torrent = None
    if not config.DEMO and not rel.get("magnet"):
        if not rel.get("download_url"):
            raise HTTPException(400, "No download link for that one.")
        try:
            rel["magnet"], torrent = await prowlarr.fetch_download(http, rel["download_url"])
        except httpx.HTTPError:
            raise HTTPException(502, "Couldn't fetch that book's link. Try another version.")
        if not rel["magnet"] and not torrent:
            raise HTTPException(502, "Couldn't fetch that book's link. Try another version.")

    title, author, cover = body.title, body.author, body.cover
    if not title:
        m = await covers.lookup(http, rel["title"])
        title, author, cover = m.get("title") or clean(rel["title"]), m.get("author", ""), m.get("cover", "")
    user = auth.current_user(request) or {}
    who = user.get("name") or user.get("email") or ""
    job = jobs.create(release=rel, title=title, author=author, cover=cover, torrent=torrent,
                      wish=wish, requested_by=who)
    return jobs.public(job)


# ---------- the page behind the link in a book-request alert (no sign-in; the link is signed) ----------

def _wish_or_404(job_id: str, t: str) -> dict:
    job = jobs.get(job_id)
    if not job or not auth.check_link_token("wish:" + job_id, t):
        raise HTTPException(404, "This link isn't valid.")
    return job


_HOOK_STYLE = """
body{font:18px/1.45 system-ui,sans-serif;margin:0;padding:24px;background:#f6f1e9;color:#2b2420}
main{max-width:520px;margin:auto} img{width:140px;border-radius:12px;float:right;margin:0 0 12px 12px}
.muted{color:#6d625a} .state{font-weight:700;margin:18px 0}
button{font:inherit;font-weight:700;border:0;border-radius:12px;padding:14px 18px;margin:6px 8px 0 0;cursor:pointer}
.yes{background:#2f6b4f;color:#fff} .no{background:#e4dbcf;color:#2b2420}
code{font-size:13px;word-break:break-all;display:block;background:#fffdf9;padding:10px;border-radius:8px;margin-top:6px}
"""


@app.get("/hook/wish/{job_id}", response_class=HTMLResponse)
async def wish_page(job_id: str, t: str = ""):
    job = _wish_or_404(job_id, t)
    e = html.escape
    facts = " · ".join(x for x in ((job.get("format") or "").upper(),
                                   jobs._size(job["size"]) if job.get("size") else "",
                                   f"{job['seeders']} seeders" if job.get("seeders") else "",
                                   job.get("indexer") or "") if x)
    state = {
        jobs.WISHED: "Waiting for you.",
        jobs.UNAVAILABLE: "You marked this as not available.",
        "done": "Done: it's in the library.",
        "error": f"Failed: {job.get('message', '')}",
    }.get(job["status"], f"Adding it: {job.get('message', '')} ({round((job.get('progress') or 0) * 100)}%)")
    buttons = ""
    if job["status"] == jobs.WISHED:
        q = f"?t={e(t)}"
        buttons = (f'<form method="post" action="/hook/wish/{e(job_id)}/add{q}" style="display:inline">'
                   f'<button class="yes">Add to TorBox</button></form>'
                   f'<form method="post" action="/hook/wish/{e(job_id)}/decline{q}" style="display:inline">'
                   f'<button class="no">Not available</button></form>'
                   f'<p class="muted">Adding starts a real download on TorBox; it can take hours or days, '
                   "and it shows up in the library by itself when it’s done.</p>")
    magnet = job.get("magnet") or (torbox.magnet_for(job["hash"]) if job.get("hash") else "")
    cover_html = f'<img src="{e(job.get("cover") or "")}" alt="">' if job.get("cover") else ""
    magnet_html = (f'<p class="muted" style="clear:both">Magnet (to add it by hand):<code>{e(magnet)}</code></p>'
                   if magnet else "")
    title, author = e(job["title"]), e(job.get("author") or "")
    who, release = e(job.get("requested_by") or "someone"), e(job.get("release_title") or "")
    return f"""<!doctype html><html><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1"><title>Request: {title}</title>
<style>{_HOOK_STYLE}</style></head><body><main>
{cover_html}
<h1>{title}</h1>
<p class="muted">{author}</p>
<p>Asked for by {who}. {e(facts)}</p>
<p class="muted">Release: {release}</p>
<p class="state">{e(state)}</p>
{buttons}
{magnet_html}
</main></body></html>"""


@app.post("/hook/wish/{job_id}/add")
async def wish_add(job_id: str, t: str = ""):
    job = _wish_or_404(job_id, t)
    jobs.approve(job)
    return RedirectResponse(f"/hook/wish/{job_id}?t={t}", status_code=303)


@app.post("/hook/wish/{job_id}/decline")
async def wish_decline(job_id: str, t: str = ""):
    job = _wish_or_404(job_id, t)
    jobs.decline(job)
    return RedirectResponse(f"/hook/wish/{job_id}?t={t}", status_code=303)


@app.get("/api/jobs")
async def list_jobs():
    return jobs.all_jobs()


@app.delete("/api/jobs/{job_id}")
async def delete_job(job_id: str):
    if not jobs.remove(job_id):
        raise HTTPException(400, "Can't remove that one yet")
    return {"ok": True}


@app.get("/privacy")
async def privacy():
    # Public (no sign-in): Google's sign-in setup asks for a privacy policy address.
    return FileResponse(os.path.join(STATIC, "privacy.html"))


@app.get("/")
async def index():
    return FileResponse(os.path.join(STATIC, "index.html"), headers={"Cache-Control": "no-cache"})


app.mount("/", StaticFiles(directory=STATIC), name="static")
