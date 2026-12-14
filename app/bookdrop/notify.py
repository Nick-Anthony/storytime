"""Alerts to your phone through ntfy (https://ntfy.sh). Never raises: a failed alert is only logged."""
import logging

import httpx

from . import config

log = logging.getLogger("bookdrop.notify")


def enabled() -> bool:
    return bool(config.NTFY_TOPIC)


async def send(title: str, message: str, *, priority: int = 3, tags: list[str] | None = None,
               click: str | None = None, actions: list[dict] | None = None) -> bool:
    if not enabled():
        log.info("alert (ntfy not set up): %s: %s", title, message)
        return False
    body = {"topic": config.NTFY_TOPIC, "title": title, "message": message[:3500], "priority": priority}
    if tags:
        body["tags"] = tags
    if click:
        body["click"] = click
    if actions:
        body["actions"] = actions[:3]
    headers = {"Authorization": f"Bearer {config.NTFY_TOKEN}"} if config.NTFY_TOKEN else {}
    try:
        async with httpx.AsyncClient() as client:
            r = await client.post(config.NTFY_URL, json=body, headers=headers, timeout=20)
            r.raise_for_status()
        return True
    except httpx.HTTPError as e:
        log.warning("couldn't send alert %r: %s", title, e)
        return False
