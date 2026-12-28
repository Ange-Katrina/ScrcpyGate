"""Pinned HTTP connections and bounded replies for OnePush deliveries."""

import http.client
import socket
from functools import partial
from urllib.request import HTTPHandler, HTTPRedirectHandler, HTTPSHandler


def _pinned(connection, ip, host, **kwargs):
    """Use the original hostname for TLS verification and the approved address for TCP."""
    client = connection(host, **kwargs)

    def connect(address, timeout, source_address=None):
        """Prevent a second hostname lookup after the outbound check."""
        return socket.create_connection((ip, address[1]), timeout, source_address)

    client._create_connection = connect
    return client


class PinnedHTTPHandler(HTTPHandler):
    def __init__(self, ip):
        """Bind this handler to the approved address."""
        super().__init__()
        self.connection = partial(_pinned, http.client.HTTPConnection, ip)

    def http_open(self, req):
        """Open a local HTTP notification endpoint."""
        return self.do_open(self.connection, req)


class PinnedHTTPSHandler(HTTPSHandler):
    def __init__(self, ip):
        """Bind this handler to the approved address."""
        super().__init__()
        self.connection = partial(_pinned, http.client.HTTPSConnection, ip)

    def https_open(self, req):
        """Keep urllib's certificate verification context."""
        return self.do_open(self.connection, req, context=self._context)


class NoRedirectHandler(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        """Never forward a delivery to a second destination."""
        return None


def read_response(response):
    """Limit both declared and streamed response bodies to 64 KiB."""
    limit = 65536
    try:
        length = int(response.headers.get("Content-Length") or 0)
    except ValueError:
        length = 0
    if length > limit:
        raise ValueError("notification_response_too_large")
    data = bytearray()
    while len(data) <= limit:
        chunk = response.read(min(8192, limit + 1 - len(data)))
        if not chunk:
            return bytes(data)
        data.extend(chunk)
    raise ValueError("notification_response_too_large")
