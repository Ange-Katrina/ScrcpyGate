"""Explicit ALAS setup. Web requests cannot supply installer paths or commands."""
from __future__ import annotations

import http.client
import json
import os
import socket
import struct
import sys
import time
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


def _address():
    # Abstract Linux sockets disappear on exit and require no host mounts.
    return "\0scrcpygate-runtime-" + str(os.getuid()) + "-" + str(os.stat('/proc/self/ns/mnt').st_ino)


def _local_peer(sock):
    return struct.unpack("3i", sock.getsockopt(socket.SOL_SOCKET, socket.SO_PEERCRED, 12))[1] == os.getuid()


def request_host(action, ticket):
    if sys.platform.startswith("linux"):
        try:
            with socket.socket(socket.AF_UNIX) as conn:
                conn.settimeout(100 if action in ("install", "start") else 20)
                conn.connect(_address())
                if not _local_peer(conn):
                    return {"state": "unavailable"}
                conn.sendall(json.dumps({"action": action, "ticket": ticket}).encode() + b"\n")
                return json.loads(conn.makefile("rb").readline(8192))
        except (ConnectionRefusedError, FileNotFoundError):
            pass
        except (OSError, ValueError):
            return {"state": "interrupted"}
    return {"state": probe(), "url": DEFAULT} if action == "detect" else {"state": "unavailable"}


def assist():
    """One administrator-started session. Only a fresh detection can authorize install."""
    import secrets

    ticket = next_action = None
    with socket.socket(socket.AF_UNIX) as server:
        server.bind(_address())
        server.listen(1)
        print("ready", flush=True)
        deadline = time.monotonic() + 600
        while time.monotonic() < deadline:
            server.settimeout(max(.1, deadline - time.monotonic()))
            try:
                conn, _ = server.accept()
            except TimeoutError:
                return
            with conn:
                conn.settimeout(5)
                if not _local_peer(conn):
                    continue
                try:
                    msg = json.loads(conn.makefile("rb").readline(1024))
                except (OSError, ValueError):
                    continue
                if not isinstance(msg, dict):
                    continue
                action = msg.get("action")
                if action == "detect" or (ticket and action == next_action and msg.get("ticket") == ticket):
                    ticket = next_action = None
                    print(action, flush=True)
                    result = json.loads(sys.stdin.readline())
                    if action == "link" and result.get("token"):
                        result = connect(result["url"], result["token"])
                    next_action = {"available": "install", "stopped": "start", "managed": "link"}.get(result["state"])
                    if next_action:
                        ticket = secrets.token_hex(16)
                        result["ticket"] = ticket
                        result["next"] = next_action
                else:
                    result = {"state": "unavailable"}
                result.pop("token", None)
                try:
                    conn.sendall(json.dumps(result).encode() + b"\n")
                except OSError:
                    pass
                if action == "link" and result["state"] == "connected":
                    return


if __name__ == "__main__":
    if sys.argv[1:] == ["assist"]:
        assist()
    elif sys.argv[1:] == ["connect"]:
        data = json.load(sys.stdin)
        result = connect(data["url"], data["token"])
        print(json.dumps(result))
        if result["state"] != "connected":
            sys.exit(1)
