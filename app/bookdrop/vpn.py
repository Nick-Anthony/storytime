"""Moves the VPN container (gluetun) to another server when AudiobookBay blocks the current one.

gluetun picks a random server matching VPN_COUNTRIES each time it connects, so stopping and
starting its connection gives a new address. Only AudiobookBay uses the VPN, so nothing else
notices. Switches are capped per day: if a few don't help, the site is down rather than blocking.
"""
import asyncio
import logging
import time

import httpx

from . import config

log = logging.getLogger("bookdrop.vpn")

DAY = 24 * 3600
IP_WAIT_SECONDS = 60
_switches: list[float] = []
_lock = asyncio.Lock()


def enabled() -> bool:
    return bool(config.ABB_PROXY and config.VPN_CONTROL_URL and config.VPN_MAX_SWITCHES > 0)


def recent_switches() -> int:
    """How many times the VPN was switched in the last 24 hours."""
    _switches[:] = [t for t in _switches if time.time() - t < DAY]
    return len(_switches)


async def _set(client: httpx.AsyncClient, status: str) -> None:
    r = await client.put(f"{config.VPN_CONTROL_URL}/v1/vpn/status", json={"status": status}, timeout=30)
    r.raise_for_status()


async def _start(client: httpx.AsyncClient) -> None:
    """Never leave the VPN stopped because of one failed call."""
    for attempt in range(5):
        try:
            return await _set(client, "running")
        except httpx.HTTPError:
            if attempt == 4:
                raise
            await asyncio.sleep(3)


async def _address(client: httpx.AsyncClient) -> str:
    try:
        r = await client.get(f"{config.VPN_CONTROL_URL}/v1/publicip/ip", timeout=10)
        r.raise_for_status()
        return r.json().get("public_ip") or ""
    except (httpx.HTTPError, ValueError, AttributeError):
        return ""


async def _reconnect(client: httpx.AsyncClient) -> str:
    """Drop the connection and make a new one. Returns the new address ("" if it isn't up yet)."""
    try:
        await _set(client, "stopped")
    finally:
        await _start(client)
    deadline = time.monotonic() + IP_WAIT_SECONDS
    while time.monotonic() < deadline:
        if ip := await _address(client):
            return ip
        await asyncio.sleep(3)
    return ""


async def switch(why: str) -> bool:
    """Move to another VPN server. False if that's turned off, used up for today, or failed."""
    if not enabled():
        return False
    async with _lock:
        if recent_switches() >= config.VPN_MAX_SWITCHES:
            log.warning("not switching VPN server: already switched %d times in 24 hours", len(_switches))
            return False
        _switches.append(time.time())
        log.info("switching VPN server: AudiobookBay %s", why)
        try:
            async with httpx.AsyncClient() as client:
                old = await _address(client)
                new = await _reconnect(client)
                if new and new == old:  # the random pick landed on the same server
                    new = await _reconnect(client)
        except httpx.HTTPError as e:
            log.warning("couldn't switch VPN server (%s: %s); check the storytime-vpn container",
                        type(e).__name__, e)
            return False
        if not new:
            log.warning("VPN restarted but has no address yet; check the storytime-vpn container")
            return False
        log.info("VPN address is now %s (was %s)", new, old or "unknown")
        return new != old
