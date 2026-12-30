"""Keep ScrcpyGate's OnePush adapters aligned with the installed package."""

from __future__ import annotations

import io
import unittest
from unittest.mock import patch
import re
import os
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

from onepush import all_providers
from workers.onepush.sender import send

ROOT = Path(__file__).resolve().parents[1]


class ChannelTests(unittest.TestCase):
    """Run each notifier up to the final transport boundary, without sending any messages."""

    def test_pinned_notification_transport(self):
        """Connect to the validated IP while retaining the TLS hostname and blocking redirects."""
        from workers.onepush.transport import NoRedirectHandler, PinnedHTTPHandler, PinnedHTTPSHandler

        for handler in [PinnedHTTPHandler("192.0.2.1"), PinnedHTTPSHandler("192.0.2.1")]:
            with patch.object(handler, "do_open") as opened:
                if isinstance(handler, PinnedHTTPSHandler):
                    handler.https_open(None)
                else:
                    handler.http_open(None)
                conn = opened.call_args.args[0]("notify.example.org")
                self.assertEqual(conn.host, "notify.example.org")
                with patch("socket.create_connection") as connect:
                    conn._create_connection((conn.host, conn.port), 5)
                    connect.assert_called_once_with(("192.0.2.1", conn.port), 5, None)
        self.assertIsNone(NoRedirectHandler().redirect_request(None, None, 302, "", {}, "https://other.example.org"))

    def test_delivery_response_limit(self):
        """Reject oversized notification replies even if no length was declared."""
        from workers.onepush.transport import read_response

        for length, body in [("65537", b""), (None, b"x" * 65537)]:
            response = io.BytesIO(body)
            response.headers = {"Content-Length": length}
            with self.assertRaisesRegex(ValueError, "notification_response_too_large"):
                read_response(response)

    def test_catalog_and_loopback(self):
        """Verify the registry and exercise real local HTTP deliveries."""
        self.assertEqual(main(),0)

    def test_http_channels(self):
        """Each native HTTP provider must produce a request through the pinned transport."""
        from onepush import get_notifier

        for name in set(all_providers()) - {"custom", "gocqhttp", "smtp"}:
            with self.subTest(provider=name):
                params = {k: "example" for k in get_notifier(name).params["required"] if k not in ("content", "title")}
                for key in ("url", "webhook"):
                    if key in params:
                        params[key] = "https://example.org/service"
                if name == "bark":
                    params = {"key": "example"}
                with patch("workers.onepush.sender._resolved_target", return_value="127.0.0.1"), \
                     patch("workers.onepush.sender.build_opener") as build, \
                     patch("socket.socket.connect", side_effect=AssertionError("unexpected network access")):
                    opened = build.return_value.open
                    opened.return_value.__enter__.return_value = response = io.BytesIO(
                        b'{"errcode":0,"code":0,"access_token":"example","expires_in":7200}')
                    response.status, response.headers = 200, {}
                    send({"provider": name, "params": params}, {"title": "Test", "message": "Hello"})
                    self.assertTrue(opened.called)

    def test_mail_headers(self):
        """The OnePush SMTP provider uses case-sensitive envelope fields."""
        import smtplib
        from workers.onepush.sender import _PinnedSMTPSSL

        params = {"host":"mail.example.org", "ssl":True, "port":465, "user":"admin@example.org",
                  "password":"value", "fromaddr":"from@example.org", "to":"to@example.org"}
        with patch.object(smtplib, "SMTP_SSL"), patch.object(smtplib, "SMTP"), \
             patch.object(_PinnedSMTPSSL, "__init__",return_value=None), \
             patch.object(_PinnedSMTPSSL, "login"), patch.object(_PinnedSMTPSSL, "__exit__"), \
             patch.object(_PinnedSMTPSSL, "send_message",return_value={}) as deliver:
            send({"provider":"smtp","params":params},{"title":"Test","message":"Hello"})
            message = deliver.call_args[0][0]
            self.assertEqual(message["To"],params["to"])
            self.assertEqual(message["From"],params["fromaddr"])


def main() -> int:
    """Compare the Go channel catalog with OnePush's runtime registry."""
    source = (ROOT / "server/internal/notification/providers.go").read_text(encoding="utf-8")
    supported = set(re.findall(r'"([a-z0-9]+)":\s*\{', source))
    installed = set(all_providers())
    missing = sorted(installed - supported)
    extra = sorted(supported - installed)
    if missing or extra:
        raise SystemExit(f"OnePush provider mismatch: missing={missing}, extra={extra}")
    received = []

    class Handler(BaseHTTPRequestHandler):
        def do_POST(self):
            received.append((self.path, self.rfile.read(int(self.headers.get("Content-Length", "0"))).decode()))
            self.send_response(200)
            self.end_headers()
            self.wfile.write(b"ok")

        def log_message(self, *_args):
            return

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    previous = os.environ.get("NOTIFICATION_ALLOWED_HOSTS")
    os.environ["NOTIFICATION_ALLOWED_HOSTS"] = "127.0.0.1"
    try:
        send({"provider": "ntfy", "params": {"url": f"http://127.0.0.1:{server.server_port}", "topic": "sandbox"}},
             {"title": "Test", "message": "Local test", "event": "test"})
        send({"provider": "pushdeer", "params": {"url": f"http://127.0.0.1:{server.server_port}", "pushkey": "sandbox"}},
             {"title": "Test", "message": "Local form test", "event": "test"})
    finally:
        server.shutdown()
        server.server_close()
        if previous is None:
            os.environ.pop("NOTIFICATION_ALLOWED_HOSTS", None)
        else:
            os.environ["NOTIFICATION_ALLOWED_HOSTS"] = previous
    if len(received) != 2 or not any("Local test" in body for _, body in received) or not any("Local form test" in body for _, body in received):
        raise SystemExit(f"OnePush local worker check failed: {received!r}")
    print(f"OnePush provider catalog matches all_providers ({len(installed)} providers)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
