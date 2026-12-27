"""Bounded, DNS-pinned HTTP transport used by both ScrcpyGate entrypoints."""
from __future__ import annotations

import ipaddress
import json
import os
import socket
import smtplib
import ssl
from urllib.error import HTTPError
from urllib.parse import urlencode, urlsplit
from urllib.request import ProxyHandler, Request, build_opener

from app.alas_network import _NoRedirectHandler, _PinnedHTTPHandler, _PinnedHTTPSHandler
from app.alas_response import ResponseBodyTooLarge, read_bounded_response


def _resolved_target(url: str) -> str:
    """Resolve once and validate all addresses before sending."""
    parsed = urlsplit(url)
    if parsed.scheme not in ("http", "https") or not parsed.hostname or parsed.username or parsed.password or parsed.fragment:
        raise ValueError("invalid_notification_url")
    try:
        port = parsed.port
        if port is not None and not 1 <= port <= 65535:
            raise ValueError("invalid_notification_url")
        addresses = socket.getaddrinfo(parsed.hostname, port or (443 if parsed.scheme == "https" else 80), type=socket.SOCK_STREAM)
        private_allowed = {host.strip().lower() for host in os.environ.get("NOTIFICATION_ALLOWED_HOSTS", "").split(",") if host.strip()}
        if not addresses or not all(
            parsed.scheme == "https" if ipaddress.ip_address(entry[4][0]).is_global
            else parsed.hostname.lower() in private_allowed
            for entry in addresses
        ):
            raise ValueError("notification_target_unavailable")
        return addresses[0][4][0]
    except OSError as exc:
        raise ValueError("notification_target_unavailable") from exc


class _PinnedSMTP(smtplib.SMTP):
    """Connect SMTP only to an address approved before the socket opens."""

    def _get_socket(self, host, port, timeout):
        """Open the SMTP socket to the address validated for this host."""
        address = _resolved_target(f"https://{host}:{port}")
        return socket.create_connection((address, port), timeout)


    def starttls(self, **kwargs):
        """Verify the server certificate before OnePush submits the SMTP password."""
        return super().starttls(context=ssl.create_default_context())


class _PinnedSMTPSSL(smtplib.SMTP_SSL):
    """Pin SMTP over TLS while retaining certificate hostname verification."""

    def _get_socket(self, host, port, timeout):
        """Open a pinned SMTP socket and verify TLS against the configured hostname."""
        address = _resolved_target(f"https://{host}:{port}")
        sock = socket.create_connection((address, port), timeout)
        return ssl.create_default_context().wrap_socket(sock, server_hostname=host)


def send(config: dict, variables: dict[str, str]) -> None:
    """Perform a single delivery using a template already rendered by the caller."""
    from onepush import all_providers
    if config["provider"] not in all_providers():
        raise ValueError("unsupported_provider")
    import requests
    from onepush import get_notifier

    url = config.get("url", "")
    if config["provider"] == "gocqhttp":
        url = url.rstrip("/")
    notifier = get_notifier(config["provider"])
    params = dict(config.get("params") or {})
    if config["provider"] == "smtp":
        if bool(params.get("ssl")) == bool(params.get("starttls")):
            raise ValueError("select_one_smtp_tls_mode")
        params["From"] = params.pop("fromaddr", None)
        params["To"] = params.pop("to", None)
        params["port"] = int(params.get("port") or (465 if params.get("ssl") else 587))
        # The worker handles exactly one delivery and exits.
        smtplib.SMTP = _PinnedSMTP
        smtplib.SMTP_SSL = _PinnedSMTPSSL
    elif config["provider"] == "lark":
        # OnePush 1.10 lists these as optional but requires both keyword arguments.
        params.setdefault("keyword", "")
        params.setdefault("sign", "")

    def bounded_request(method, target, _proxies=None, **kwargs):
        """Enforce the chosen endpoint, time limit and response size."""
        if config["provider"] in {"custom", "gocqhttp"} and target != (url + "/send_msg" if config["provider"] == "gocqhttp" else url):
            raise ValueError("notification_target_changed")
        address = _resolved_target(target)
        headers = dict(kwargs.get("headers") or {})
        headers.update(config.get("headers") or {})
        body = None
        if "params" in kwargs:
            query = urlencode({key: value for key, value in kwargs["params"].items() if value is not None})
            target += ("&" if urlsplit(target).query else "?") + query
        elif "json" in kwargs:
            body = json.dumps(kwargs["json"], ensure_ascii=False).encode("utf-8")
            headers["Content-Type"] = "application/json"
        elif "data" in kwargs:
            body = urlencode({key: value for key, value in kwargs["data"].items() if value is not None}, doseq=True).encode("utf-8")
            headers["Content-Type"] = "application/x-www-form-urlencoded"
        else:
            raise ValueError("notification_request_unsupported")
        request = Request(target, data=body, headers=headers, method=method.upper())
        opener = build_opener(
            ProxyHandler({}), _NoRedirectHandler(), _PinnedHTTPHandler(address), _PinnedHTTPSHandler(address)
        )
        try:
            with opener.open(request, timeout=5) as upstream:
                content = read_bounded_response(upstream, 65536, chunk_size=8192)
                status_code = upstream.status
                response_headers = dict(upstream.headers)
        except HTTPError as exc:
            exc.close()
            raise ValueError("notification_http_error") from None
        except ResponseBodyTooLarge:
            raise ValueError("notification_response_too_large") from None
        response = requests.Response()
        response.status_code = status_code
        response.url = target
        response.headers.update(response_headers)
        response._content = content
        return response

    notifier.request = bounded_request
    if config["provider"] == "gocqhttp":
        response = notifier.notify(
            endpoint=url, token=config.get("token"), user_id=int(params.get("user_id") or variables["qq"]),
            message_type="private", title=variables["title"], content=variables["message"],
        )
    elif config["provider"] == "custom":
        response = notifier.notify(
            url=url, method=config.get("method", "POST"), datatype="json",
            data=config["template"],
        )
    else:
        for key, value in params.items():
            if isinstance(value, str):
                for name, replacement in variables.items():
                    value = value.replace("{" + name + "}", replacement)
                params[key] = value
        response = notifier.notify(title=variables["title"], content=variables["message"], **params)
    if response is None or (config["provider"] == "smtp" and response):
        raise RuntimeError("notification_no_response")
    if config["provider"] == "gocqhttp":
        try:
            result = response.json()
        except ValueError as exc:
            raise RuntimeError("notification_invalid_response") from exc
        if not isinstance(result, dict) or result.get("retcode") not in (0, "0") or result.get("status") == "failed":
            raise RuntimeError("notification_rejected")
