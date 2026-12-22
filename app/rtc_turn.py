"""Issue independent, expiring Cloudflare TURN allocations for a single authorized viewer."""
from __future__ import annotations

import asyncio
import os
import re

import httpx

from . import geo_access, runtime_settings, security

_UDP = "turn:turn.cloudflare.com:3478?transport=udp"
_UDP_ALT = "turn:turn.cloudflare.com:443?transport=udp"
_TLS = "turns:turn.cloudflare.com:443?transport=tcp"
_API = "https://rtc.live.cloudflare.com/v1/turn/keys/{}/credentials/generate-ice-servers"


def _key():
    key_id = os.getenv("SG_TURN_KEY_ID", "").strip()
    token = os.getenv("SG_TURN_KEY_API_TOKEN", "").strip()
    if re.fullmatch(r"[a-zA-Z0-9_-]{1,128}", key_id) and token:
        return key_id, token
    return None


def configured() -> bool:
    return bool(_key())


def available(request) -> bool:
    # Use the application's trusted-proxy policy on BOTH page and viewer socket.
    return bool(configured() and runtime_settings.webrtc_enabled()
                and runtime_settings.turn_transport() in ("auto", "tls")
                and geo_access.classify_ip(security.client_ip(request))[0] == "public")


def _server(items, *, tls_only=False):
    allowed = (_TLS,) if tls_only else (_UDP, _UDP_ALT, _TLS)
    if isinstance(items, dict):
        items = [items]
    for item in items if isinstance(items, list) else ():
        if not isinstance(item, dict):
            continue
        urls = item.get("urls")
        if isinstance(urls, str):
            urls = [urls]
        if not isinstance(urls, list):
            continue
        if not all(isinstance(item.get(k), str) and 0 < len(item[k]) <= 2048 for k in ("username", "credential")):
            continue
        selected = [url for url in allowed if url in urls]
        if not selected:
            continue
        return {"urls": selected,
                "username": item["username"], "credential": item["credential"]}
    raise ValueError("TURN allocation unavailable")


async def issue_pair():
    key = _key()
    if not key:
        raise ValueError("TURN disabled")
    key_id, token = key
    transport = runtime_settings.turn_transport()
    if transport not in ("auto", "tls"):
        raise ValueError("Invalid TURN transport")
    async with httpx.AsyncClient(timeout=4, trust_env=False, follow_redirects=False) as client:
        async def issue():
            # Retry only the affected leg, within the original pair deadline.
            # A read timeout may mean the POST already issued credentials.
            async def request():
                return await client.post(_API.format(key_id), headers={"Authorization": "Bearer " + token},
                                         json={"ttl": 14400})

            try:
                response = await request()
            except (httpx.ConnectTimeout, httpx.ConnectError):
                response = None
            if response is None or (response.status_code in (502, 503, 504) and "retry-after" not in response.headers):
                await asyncio.sleep(0.2)
                response = await request()
            response.raise_for_status()
            body = response.json()
            return _server(body.get("iceServers") if isinstance(body, dict) else None,
                           tls_only=transport == "tls")

        try:
            async with asyncio.timeout(6), asyncio.TaskGroup() as group:
                browser = group.create_task(issue())
                gateway = group.create_task(issue())
        except (ExceptionGroup, TimeoutError):
            # Do not surface an HTTP exception, URL, credentials or response body.
            raise ConnectionError("TURN allocation failed") from None
        return browser.result(), gateway.result()


def relay_only(sdp) -> bool:
    if not isinstance(sdp, str) or len(sdp) > 128 * 1024:
        return False
    candidates = [line.split() for line in sdp.splitlines() if line.startswith("a=candidate:")]
    return bool(candidates) and all(c[6:8] == ["typ", "relay"] for c in candidates)
