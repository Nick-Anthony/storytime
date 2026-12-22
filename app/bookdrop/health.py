"""Checks the moving parts every few minutes and alerts you when one breaks, and when it's fixed.

One alert per change: nothing repeats while something stays broken. A check has to fail a few
times in a row first, so a one-off blip (a slow website, a restart) doesn't wake you up.
"""
import asyncio
import logging
import time

import httpx

from . import abb, config, library, notify, vpn

log = logging.getLogger("bookdrop.health")


ABB_ALERT_AFTER = 3  # AudiobookBay failures in a row, which leaves time for a couple of VPN switches


class Problem(Exception):
    pass


async def _mount(client: httpx.AsyncClient) -> None:
    if not await library.mount_ok():
        raise Problem(f"The TorBox mount isn't there ({config.TORBOX_MOUNT_DIR}). Check the storytime-rclone container.")
    try:
        await asyncio.wait_for(asyncio.to_thread(library._list_mount), timeout=60)
    except asyncio.TimeoutError:
        raise Problem("The TorBox mount isn't answering (listing it took over a minute).")


async def _torbox(client: httpx.AsyncClient) -> None:
    r = await client.get(f"{config.TORBOX_BASE}/user/me",
                         headers={"Authorization": f"Bearer {config.TORBOX_API_KEY}"}, timeout=30)
    if r.status_code in (401, 403):
        raise Problem("TorBox rejected the API key. Did it change, or did the plan run out?")
    if r.status_code >= 400:
        raise Problem(f"TorBox's API answered HTTP {r.status_code}.")


async def _audiobookshelf(client: httpx.AsyncClient) -> None:
    r = await client.get(f"{config.ABS_URL}/ping", timeout=20)
    if r.status_code != 200:
        raise Problem(f"Audiobookshelf answered HTTP {r.status_code}.")


async def _audiobookbay(client: httpx.AsyncClient) -> None:
    # Loading the site too often is what gets an address blocked, so this mostly goes by how
    # searches are doing (see abb.check), and it takes a few failures in a row to be a problem.
    await abb.check(client)
    if abb.fails < ABB_ALERT_AFTER:
        return
    if not config.ABB_PROXY:
        hint = "If the site moved to a new address, set ABB_URL."
    elif switches := vpn.recent_switches():
        hint = (f"Tried {switches} other VPN server(s) in the last day. Check the storytime-vpn container's "
                "logs; if the VPN is fine, the site may be down or have moved (set ABB_URL).")
    else:
        hint = "Check the storytime-vpn container's logs."
    raise Problem(f"AudiobookBay isn't working at {config.ABB_URL}: {abb.last_error}. {hint}")


async def _prowlarr(client: httpx.AsyncClient) -> None:
    r = await client.get(f"{config.PROWLARR_URL}/api/v1/health",
                         headers={"X-Api-Key": config.PROWLARR_API_KEY}, timeout=20)
    if r.status_code != 200:
        raise Problem(f"Prowlarr answered HTTP {r.status_code}.")
    issues = [i.get("message", "") for i in r.json()
              if i.get("type") == "error" or (i.get("type") == "warning" and "ndexer" in str(i.get("source", "")))]
    if issues:
        raise Problem("Prowlarr: " + " ".join(issues))


# name -> (check, how many failures in a row before alerting)
def _checks() -> dict:
    checks = {"TorBox mount": (_mount, 2), "TorBox": (_torbox, 3)}
    if config.ABS_URL:
        checks["Audiobookshelf"] = (_audiobookshelf, 2)
    if config.ABB_ENABLED:
        checks["AudiobookBay"] = (_audiobookbay, 1)  # counts its own failures
    if config.PROWLARR_READY:
        checks["Prowlarr"] = (_prowlarr, 3)
    return checks


_state: dict[str, dict] = {}


async def check_once() -> None:
    async with httpx.AsyncClient() as client:
        for name, (check, threshold) in _checks().items():
            st = _state.setdefault(name, {"fails": 0, "alerted": False, "since": None})
            try:
                await check(client)
            except Exception as e:
                detail = str(e) if isinstance(e, Problem) else f"{type(e).__name__}: {e}"
                st["fails"] += 1
                st["since"] = st["since"] or time.time()
                log.warning("health: %s failing (%d): %s", name, st["fails"], detail)
                if st["fails"] >= threshold and not st["alerted"]:
                    st["alerted"] = True
                    await notify.send(f"{config.APP_NAME}: {name} is down", detail,
                                      priority=4, tags=["rotating_light"])
                continue
            if st["alerted"]:
                mins = round((time.time() - (st["since"] or time.time())) / 60)
                await notify.send(f"{config.APP_NAME}: {name} is working again",
                                  f"{name} is back after about {mins} minutes.", priority=2, tags=["white_check_mark"])
            st.update(fails=0, alerted=False, since=None)


async def run_forever() -> None:
    await asyncio.sleep(90)  # let everything start first
    while True:
        try:
            await check_once()
        except Exception:
            log.exception("health check crashed")
        await asyncio.sleep(config.HEALTH_INTERVAL_MINUTES * 60)
