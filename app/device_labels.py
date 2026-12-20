"""Keep raw ADB identifiers out of user-facing device labels."""

from __future__ import annotations

import ipaddress
import re

DEFAULT_DEVICE_LABEL = "Device"
_HOST = re.compile(r"[a-z0-9_-]+(?:\.[a-z0-9_-]+)*\.?", re.ASCII | re.IGNORECASE)
_PORT = re.compile(r"[0-9]{1,5}", re.ASCII)


def _ip_literal(value: str) -> bool:
    try:
        ipaddress.ip_address(value)
    except ValueError:
        return False
    return True


def _looks_like_endpoint(label: str) -> bool:
    # Old rows, notices, and queued alerts may retain a previous or deleted
    # endpoint. Recognize only complete network addresses, not text fragments.
    if _ip_literal(label):
        return True
    host, separator, port = label.rpartition(":")
    if not separator or not _PORT.fullmatch(port) or not 1 <= int(port) <= 65535:
        return False
    if host.startswith("[") and host.endswith("]"):
        return _ip_literal(host[1:-1])
    return bool(_HOST.fullmatch(host))


def public_device_label(name: object, *, address: object = "", device_id: object = "") -> str:
    """Use a neutral label for missing names and legacy raw-target aliases."""
    label = str(name or "").strip()
    if not label or _looks_like_endpoint(label):
        return DEFAULT_DEVICE_LABEL
    if any(label.casefold() == str(target or "").strip().casefold() for target in (address, device_id)):
        return DEFAULT_DEVICE_LABEL
    return label
