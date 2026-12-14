"""Sign-in: Google (OpenID Connect, allow-listed emails) or a shared password.

Sessions are a signed cookie, so nothing is stored server side. Removing someone from
ALLOWED_EMAILS (or changing APP_PASSWORD) signs them out on their next request.
"""
import base64
import hashlib
import hmac
import json
import logging
import secrets
import time
from urllib.parse import urlencode

import httpx
from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import JSONResponse, RedirectResponse
from pydantic import BaseModel

from . import config

log = logging.getLogger("bookdrop.auth")
router = APIRouter()

COOKIE = "session"
STATE_COOKIE = "oauth_state"
MAX_AGE = 60 * 60 * 24 * 365
GOOGLE_AUTH = "https://accounts.google.com/o/oauth2/v2/auth"
GOOGLE_TOKEN = "https://oauth2.googleapis.com/token"
_key = b""


def init(secret: str) -> None:
    global _key
    _key = secret.encode()
    if config.AUTH_MODE == "google":
        if not config.GOOGLE_CLIENT_SECRET:
            log.error("GOOGLE_CLIENT_SECRET is not set: Google sign-in will fail")
        if not config.PUBLIC_URL:
            log.error("PUBLIC_URL is not set: Google sign-in needs it for the redirect address")
        if not config.ALLOWED_EMAILS:
            log.error("ALLOWED_EMAILS is empty: nobody will be able to sign in")
    log.info("sign-in mode: %s", config.AUTH_MODE)


def _secure() -> bool:
    return config.PUBLIC_URL.startswith("https://")


def _b64(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).decode().rstrip("=")


def _unb64(text: str) -> bytes:
    return base64.urlsafe_b64decode(text + "=" * (-len(text) % 4))


def _sig(raw: str) -> str:
    return hmac.new(_key, raw.encode(), hashlib.sha256).hexdigest()


def link_token(purpose: str) -> str:
    """A token for a link that works without signing in, e.g. the one in a request alert."""
    return _sig("link:" + purpose)[:32]


def check_link_token(purpose: str, token: str) -> bool:
    return bool(token) and hmac.compare_digest(token, link_token(purpose))


def _sign(data: dict) -> str:
    raw = _b64(json.dumps(data, separators=(",", ":")).encode())
    return f"{raw}.{_sig(raw)}"


def _unsign(token: str | None) -> dict | None:
    if not token or "." not in token:
        return None
    raw, sig = token.rsplit(".", 1)
    if not hmac.compare_digest(sig, _sig(raw)):
        return None
    try:
        data = json.loads(_unb64(raw))
    except ValueError:
        return None
    return data if data.get("exp", 0) > time.time() else None


def _password_tag() -> str:
    return hashlib.sha256(config.APP_PASSWORD.encode()).hexdigest()[:16]


def current_user(request: Request) -> dict | None:
    """The signed-in user, {} when sign-in is off, or None when not signed in."""
    if config.AUTH_MODE == "none":
        return {}
    data = _unsign(request.cookies.get(COOKIE))
    if not data or data.get("mode") != config.AUTH_MODE:
        return None
    if config.AUTH_MODE == "google" and data.get("email", "").lower() not in config.ALLOWED_EMAILS:
        return None
    if config.AUTH_MODE == "password" and data.get("pw") != _password_tag():
        return None
    return data


def _set_session(resp, data: dict) -> None:
    data["exp"] = int(time.time()) + MAX_AGE
    resp.set_cookie(COOKIE, _sign(data), max_age=MAX_AGE, httponly=True, samesite="lax", secure=_secure())


def _back(error: str) -> RedirectResponse:
    return RedirectResponse(f"/?login_error={error}", status_code=303)


# ---------- Google ----------

def _redirect_uri() -> str:
    return f"{config.PUBLIC_URL}/auth/google/callback"


@router.get("/auth/google")
async def google_start():
    if config.AUTH_MODE != "google":
        raise HTTPException(404)
    state = secrets.token_urlsafe(24)
    params = {
        "client_id": config.GOOGLE_CLIENT_ID,
        "redirect_uri": _redirect_uri(),
        "response_type": "code",
        "scope": "openid email profile",
        "state": state,
        "prompt": "select_account",
    }
    resp = RedirectResponse(f"{GOOGLE_AUTH}?{urlencode(params)}", status_code=303)
    resp.set_cookie(STATE_COOKIE, state, max_age=600, httponly=True, samesite="lax", secure=_secure())
    return resp


@router.get("/auth/google/callback")
async def google_callback(request: Request, code: str = "", state: str = "", error: str = ""):
    if config.AUTH_MODE != "google":
        raise HTTPException(404)
    if error or not code:
        return _back("cancelled")
    if not state or not hmac.compare_digest(state, request.cookies.get(STATE_COOKIE, "")):
        return _back("expired")

    try:
        async with httpx.AsyncClient() as client:
            r = await client.post(GOOGLE_TOKEN, data={
                "code": code,
                "client_id": config.GOOGLE_CLIENT_ID,
                "client_secret": config.GOOGLE_CLIENT_SECRET,
                "redirect_uri": _redirect_uri(),
                "grant_type": "authorization_code",
            }, timeout=15)
        r.raise_for_status()
        # The ID token came straight from Google over TLS, so its signature needn't be re-checked
        # (Google's OpenID Connect docs allow this); the claims still are.
        claims = json.loads(_unb64(r.json()["id_token"].split(".")[1]))
    except Exception as e:
        log.error("Google token exchange failed: %s", e)
        return _back("failed")

    if (claims.get("aud") != config.GOOGLE_CLIENT_ID
            or claims.get("iss") not in ("https://accounts.google.com", "accounts.google.com")
            or claims.get("exp", 0) < time.time()
            or not claims.get("email_verified")):
        log.warning("rejected Google ID token: %s", {k: claims.get(k) for k in ("aud", "iss", "email")})
        return _back("failed")

    email = str(claims.get("email", "")).lower()
    if email not in config.ALLOWED_EMAILS:
        log.warning("sign-in refused for %s (not in ALLOWED_EMAILS)", email)
        return _back("not_allowed")

    log.info("signed in: %s", email)
    resp = RedirectResponse("/", status_code=303)
    _set_session(resp, {"mode": "google", "email": email,
                        "name": claims.get("given_name") or claims.get("name") or email})
    resp.delete_cookie(STATE_COOKIE)
    return resp


# ---------- password ----------

class Login(BaseModel):
    password: str


@router.post("/api/login")
async def password_login(body: Login):
    if config.AUTH_MODE != "password" or not hmac.compare_digest(body.password, config.APP_PASSWORD):
        raise HTTPException(401, "Wrong password")
    resp = JSONResponse({"ok": True})
    _set_session(resp, {"mode": "password", "pw": _password_tag(), "name": ""})
    return resp


@router.post("/api/logout")
async def logout():
    resp = JSONResponse({"ok": True})
    resp.delete_cookie(COOKIE)
    return resp
