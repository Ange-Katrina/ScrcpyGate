"""Short-lived ALAS gateway tickets and origin-scoped sessions.

The gateway deliberately keeps its state in memory.  A ticket is only a
browser hand-off between the authenticated ScrcpyGate page and the ALAS
origin; it is never persisted or included in a WebSocket URL.
"""

from __future__ import annotations

import os
import secrets
import threading
import time
from dataclasses import dataclass, replace
from functools import lru_cache
from urllib.parse import urlparse


ALAS_ORIGIN_ENV = "ALAS_EMBED_ORIGIN"
ALAS_COOKIE = "scrcpygate_alas_sid"
ALAS_CONTEXT_QUERY = "sg_ctx"
TICKET_TTL_SECONDS = 60
GATEWAY_SESSION_TTL_SECONDS = 12 * 60 * 60
MAX_TICKETS = 4096
MAX_GATEWAY_SESSIONS = 4096


@dataclass(frozen=True)
class GatewayRecord:
    session_id: str
    username: str
    role: str
    config_name: str
    device_id: str
    expires_at: float
    gateway_id: str = ""
    context_id: str = ""


_lock = threading.RLock()
_tickets: dict[str, GatewayRecord] = {}
_sessions: dict[str, GatewayRecord] = {}


def configured_origin() -> str:
    """Return a normalized ALAS origin, or an empty string when disabled."""
    return _configured_origin(os.environ.get(ALAS_ORIGIN_ENV, "").strip())


@lru_cache(maxsize=8)
def _configured_origin(raw: str) -> str:
    if not raw or any(char.isspace() for char in raw):
        return ""
    try:
        parsed = urlparse(raw)
        if parsed.scheme not in ("http", "https") or not parsed.hostname:
            return ""
        if parsed.username is not None or parsed.password is not None or parsed.path not in ("", "/"):
            return ""
        if parsed.params or parsed.query or parsed.fragment:
            return ""
        port = parsed.port
        if port == 0:
            return ""
    except ValueError:
        return ""
    host = parsed.hostname.lower().rstrip(".")
    if not host:
        return ""
    if ":" in host and not host.startswith("["):
        host = f"[{host}]"
    default_port = 443 if parsed.scheme == "https" else 80
    suffix = f":{port}" if port and port != default_port else ""
    return f"{parsed.scheme}://{host}{suffix}"


def enabled() -> bool:
    return bool(configured_origin())


def _make_room(collection: dict[str, GatewayRecord], limit: int, now: float) -> None:
    """Sweep only on capacity pressure, before inserting under the lock."""
    if len(collection) < limit:
        return
    for key, record in tuple(collection.items()):
        if record.expires_at <= now:
            collection.pop(key, None)
    while len(collection) >= limit:
        collection.pop(next(iter(collection)), None)


def issue_ticket(
    *,
    session_id: str,
    username: str,
    role: str,
    config_name: str = "",
    device_id: str = "",
    ttl_seconds: int = TICKET_TTL_SECONDS,
) -> str:
    now = time.time()
    record = GatewayRecord(
        session_id=str(session_id or ""),
        username=str(username or ""),
        role=str(role or ""),
        config_name=str(config_name or ""),
        device_id=str(device_id or ""),
        expires_at=now + max(1, min(int(ttl_seconds), 300)),
    )
    token = secrets.token_urlsafe(32)
    with _lock:
        _make_room(_tickets, MAX_TICKETS, now)
        _tickets[token] = record
    return token


def redeem_ticket(token: str) -> GatewayRecord | None:
    value = str(token or "").strip()
    if not value:
        return None
    now = time.time()
    with _lock:
        record = _tickets.pop(value, None)
        if not record or record.expires_at <= now:
            return None
        # The ticket is a one-time, short-lived hand-off. Once redeemed, the
        # origin-scoped gateway session gets its own full lifetime.
        gateway_record = replace(
            record, expires_at=now + GATEWAY_SESSION_TTL_SECONDS, context_id=secrets.token_urlsafe(12),
        )
        sid = secrets.token_urlsafe(32)
        _make_room(_sessions, MAX_GATEWAY_SESSIONS, now)
        _sessions[sid] = gateway_record
        return replace(gateway_record, gateway_id=sid)


def cookie_name(context_id: str | None) -> str:
    """Return the per-tab cookie name for a validated public context selector."""
    value = str(context_id or "").strip()
    if not value or len(value) > 64 or not value.isascii():
        return ""
    if any(not (char.isalnum() or char in "_-") for char in value):
        return ""
    return f"{ALAS_COOKIE}_{value}"


def get_session(gateway_sid: str | None) -> GatewayRecord | None:
    value = str(gateway_sid or "").strip()
    if not value:
        return None
    now = time.time()
    with _lock:
        record = _sessions.get(value)
        if not record or record.expires_at <= now:
            _sessions.pop(value, None)
            return None
        return record


def get_context_session(context_id: str | None, gateway_sid: str | None) -> GatewayRecord | None:
    """Resolve a gateway session only when its public selector matches the cookie session."""
    value = str(context_id or "").strip()
    if not cookie_name(value):
        return None
    record = get_session(gateway_sid)
    if not record or not secrets.compare_digest(record.context_id, value):
        return None
    return record


def revoke_session(gateway_sid: str | None) -> None:
    value = str(gateway_sid or "").strip()
    if value:
        with _lock:
            _sessions.pop(value, None)


def revoke_source_sessions(hashes: set[str]) -> None:
    from .storage_core import session_token_hash
    with _lock:
        for collection in (_tickets, _sessions):
            for key, record in tuple(collection.items()):
                if session_token_hash(record.session_id) in hashes:
                    collection.pop(key, None)


def revoke_user_contexts(username: str | None) -> int:
    """Revoke pending tickets and redeemed sessions for one account."""
    value = str(username or "").strip()
    if not value:
        return 0
    removed = 0
    with _lock:
        for collection in (_tickets, _sessions):
            for key, record in tuple(collection.items()):
                if record.username == value:
                    collection.pop(key, None)
                    removed += 1
    return removed


def revoke_device_contexts(device_id: str | None, username: str | None = None) -> int:
    """Revoke Gateway contexts bound to a device, optionally for one user."""
    device = str(device_id or "").strip()
    owner = str(username or "").strip()
    if not device:
        return 0
    removed = 0
    with _lock:
        for collection in (_tickets, _sessions):
            for key, record in tuple(collection.items()):
                if str(record.device_id) != device:
                    continue
                if owner and record.username != owner:
                    continue
                collection.pop(key, None)
                removed += 1
    return removed


def clear() -> None:
    with _lock:
        _tickets.clear()
        _sessions.clear()
