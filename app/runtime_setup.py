"""Explicit ALAS setup. Web requests cannot supply installer paths or commands."""
from __future__ import annotations

import http.client
from urllib.error import HTTPError

from . import alas, alas_secrets, storage

DEFAULT = "http://127.0.0.1:22267"


def initial() -> bool:
    settings = alas.public_settings()
    return not (
        settings["enabled"] or settings["token_set"] or settings["base_url"] != DEFAULT
        or storage.get_setting("alas_setup_skipped") == "true"
    )


def probe(url=DEFAULT, token=""):
    try:
        url = alas.runtime_url_candidates(url)[0]
        endpoint, req = alas._build_api_request({"base_url": url, "token": token}, "health", "GET", None, None)
        opener, _ = alas.build_outbound_opener(endpoint)
        with opener.open(req, timeout=3) as response:
            data = alas._read_api_json(response)
        if isinstance(data, dict) and data.get("overlay") is True and data.get("ok") is True:
            return "verified" if token else "unprotected"
        return "other"
    except HTTPError as exc:
        exc.close()
        return "auth" if exc.code in (401, 403) else "other"
    except (ValueError, http.client.HTTPException, alas.ResponseBodyTooLarge):
        return "invalid"
    except OSError:
        return "unreachable"


def connect(url, token, *, replace=False):
    if not isinstance(url, str) or not isinstance(token, str) or not url or not token or len(token) > 512:
        return {"state": "invalid"}
    if not token.isascii() or not token.isprintable() or " " in token:
        return {"state": "invalid"}
    challenge = probe(url)
    if challenge != "auth":
        return {"state": challenge}
    state = probe(url, token)
    if state != "verified":
        return {"state": state}
    try:
        encrypted = alas_secrets.encrypt_token(token)
    except alas_secrets.AlasTokenError:
        return {"state": "key_missing"}

    def update(old):
        if not replace and (old.get("alas_token") or old.get("alas_enabled") == "true"
                            or old.get("alas_base_url", DEFAULT) != DEFAULT):
            raise ValueError("already configured")
        return {"alas_enabled": "true", "alas_token": encrypted,
                "alas_base_url": alas.runtime_url_candidates(url)[0], "alas_setup_skipped": "true"}

    try:
        storage.update_settings(update)
    except ValueError:
        return {"state": "configured"}
    return {"state": "connected"}
