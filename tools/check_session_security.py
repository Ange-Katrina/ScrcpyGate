"""Session lifecycle regression checks using only synthetic data."""
import os
import secrets
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import AsyncMock, patch

from fastapi import HTTPException
from starlette.requests import Request
from starlette.responses import Response
from starlette.websockets import WebSocket

from app import alas_gateway, security
from app.account_access import UserConnectionRegistry
from app.services.domain_helpers import clear_session_cookie, set_session_cookie
from app.storage_core import session_token_hash


# Preserve Winsock and the Python user site without inheriting operator settings.
CHILD_ENV = {k: os.environ[k] for k in ("SYSTEMROOT", "APPDATA") if os.name == "nt" and k in os.environ}


class SessionSecurity(unittest.IsolatedAsyncioTestCase):
    def test_gateway_origin_scoping(self):
        primary = "https://app.example.test"
        gateway = "https://alas.example.test"
        env = dict(PUBLIC_BASE_URL=primary, ALAS_EMBED_ORIGIN=gateway,
                   ALLOWED_ORIGINS=gateway, TRUST_PROXY="true", TRUSTED_PROXY_IPS="127.0.0.1")
        # Model a TLS-terminating trusted proxy; never connect to a host.
        def conn(host, origin, path, *, ws=False):
            headers = [(b"host", host.encode()), (b"x-forwarded-proto", b"https")]
            if origin:
                headers.append((b"origin", origin.encode()))
            scope = dict(type="websocket" if ws else "http", scheme="ws" if ws else "http",
                         path=path, method="GET", headers=headers, client=("127.0.0.1", 1234),
                         server=("localhost", 8080), query_string=b"")
            return WebSocket(scope, None, None) if ws else Request(scope)

        with patch.dict(os.environ, env):
            main, embed = "app.example.test", "alas.example.test:443"
            security.enforce_http_boundary(conn(main, primary, "/api/me"))
            security.enforce_http_boundary(conn(embed, gateway, "/alas/embed/proxy/"))
            security.enforce_http_boundary(conn(embed, None, "/alas/gateway"))
            with self.assertRaises(HTTPException) as denied:
                security.enforce_http_boundary(conn(main, gateway, "/api/me"))
            self.assertEqual(denied.exception.status_code, 403)
            for target, origin, path, expected in [
                (main, primary, "/ws/events", True),
                (embed, gateway, "/alas/embed/proxy/", True),
                (main, gateway, "/ws/events", False),
                (embed, gateway, "/ws/events", False),
                (embed, primary, "/alas/embed/proxy/", False),
                (embed, gateway, "/alas/embed/proxy-other", False),
            ]:
                with self.subTest(target=target, origin=origin, path=path):
                    self.assertEqual(security.websocket_origin_allowed(conn(target, origin, path, ws=True)), expected)

    def test_gateway_disabled_retains_configured_origin(self):
        allowed = "https://client.example.test"
        with patch.dict(os.environ, ALAS_EMBED_ORIGIN="", ALLOWED_ORIGINS=allowed):
            self.assertTrue(security.origin_allowed(allowed, "https://app.example.test"))
            self.assertEqual(security.normalize_origin("https://[::1]:443"), "https://[::1]")
            self.assertNotEqual(security.normalize_origin("https://app.test:8443"), "https://app.test")

    def test_https_cookie(self):
        with patch.dict(os.environ, PUBLIC_BASE_URL="https://example.test", SESSION_COOKIE_SECURE="false"):
            response = Response()
            set_session_cookie(response, "test-value")
            cookie = next(v for v in response.headers.getlist("set-cookie") if v.startswith("__Host-wsid="))
            for attr in ("HttpOnly", "Secure", "SameSite=strict", "Path=/"):
                self.assertIn(attr, cookie)
            self.assertNotIn("Domain=", cookie)
            self.assertEqual(security.session_cookie_name(), "__Host-wsid")
            response = Response()
            clear_session_cookie(response)
            self.assertEqual(len(response.headers.getlist("set-cookie")), 2)
            self.assertTrue(all("Max-Age=0" in v for v in response.headers.getlist("set-cookie")))

    async def test_revoked_hash_closes_only_matching_session(self):
        registry = UserConnectionRegistry()
        first, second = AsyncMock(), AsyncMock()
        await registry.register("viewer", first, "first")
        await registry.register("viewer", second, "second")
        ticket = alas_gateway.issue_ticket(session_id="first", username="viewer", role="user")
        self.assertEqual(await registry.close_session_hashes("viewer", {session_token_hash("first")}), 1)
        self.assertIsNone(alas_gateway.redeem_ticket(ticket))
        first.close.assert_awaited_once()
        second.close.assert_not_awaited()
        await registry.close_session_connections("viewer", "second")
        second.close.assert_awaited_once()

    def test_private_responses_and_primary_handshake(self):
        # Exercise the real ASGI routes with an isolated DB and in-process
        # transport. No server, ADB device, or external gateway is required.
        with tempfile.TemporaryDirectory() as directory:
            subprocess.run([sys.executable, "-c", """
import secrets
from starlette.testclient import TestClient
from app import storage
from app.application import app
storage.init_db()
pw = secrets.token_urlsafe(24)
storage.upsert_user("viewer", pw, "user")
primary = "https://app.example.test"
client = TestClient(app, base_url=primary, client=("127.0.0.1", 1234))
try:
    assert client.get("/api/me").status_code == 401
    login = client.post("/api/auth/login", json={"username": "viewer", "password": pw},
                        headers={"origin": primary})
    assert login.status_code == 200, login.status_code
    for path in ("/api/me", "/api/security/sessions", "/api/devices"):
        response = client.get(path)
        assert response.status_code == 200 and response.headers["cache-control"] == "no-store", path
    assert client.get("/api/me").json()["csrf_token"] == login.json()["csrf_token"]
    assert "immutable" in client.get("/shared/api.js?v=123").headers["cache-control"]
    with client.websocket_connect("wss://app.example.test/ws/events", headers={"origin": primary}) as ws:
        assert ws.receive_json()["type"] == "hello"
    assert client.get("https://alas.example.test/api/me").status_code == 404
    assert client.get("https://alas.example.test/alas/gateway", follow_redirects=False).status_code == 401
finally:
    client.close()
"""], env={**CHILD_ENV, "WEB_SCRCPY_DATA_DIR": directory,
            "INITIAL_ADMIN_PASSWORD": secrets.token_urlsafe(24),
            "PUBLIC_BASE_URL": "https://app.example.test",
            "ALAS_EMBED_ORIGIN": "https://alas.example.test"}, check=True)

    def test_rotation_eviction_and_disable(self):
        with tempfile.TemporaryDirectory() as directory:
            subprocess.run([sys.executable, "-c", """
from app import storage as db, runtime_settings as rt
import secrets
db.init_db()
db.upsert_user('viewer', secrets.token_urlsafe(22), 'user')
rt.install({'MAX_SESSIONS_PER_USER': 2})
a = db.create_session('viewer', device_id='first')
b = db.create_session('viewer', device_id='second')
assert b['device_changed']
c = db.create_session('viewer')
assert c['revoked'] == {db.session_token_hash(a['sid'])}
assert db.get_session(a['sid']) is None
assert db.delete_other_sessions('viewer', c['sid']) == {db.session_token_hash(b['sid'])}
d = db.create_session('viewer', previous_sid=c['sid'])
assert db.get_session(c['sid']) is None
other = db.create_session('viewer')
fresh = secrets.token_urlsafe(32)
assert db.change_user_password('viewer', secrets.token_urlsafe(25),
    confirmed_hash=db.get_user('viewer')['password_hash'], keep_sid=d['sid'], replacement_sid=fresh) == 1
assert not db.get_session(d['sid']) and not db.get_session(other['sid'])
assert db.get_session(fresh)['csrf_token'] != d['csrf_token']
assert db.get_session(fresh)['absolute_expires_at'] == d['absolute_expires_at']
db.upsert_user('viewer', None, 'user', enabled=False)
assert not db.get_session(fresh)
"""], env={**CHILD_ENV, "WEB_SCRCPY_DATA_DIR": directory, "INITIAL_ADMIN_PASSWORD": secrets.token_urlsafe(24)}, check=True)

    def test_guard_worker_restart(self):
        with tempfile.TemporaryDirectory() as directory:
            subprocess.run([sys.executable, "-c", """
import time
from app import security as guard, storage
storage.init_db()
guard.enable_login_guard_persistence()
with guard._LOGIN_RATE_LIMIT_LOCK:
    guard._LOGIN_LOCKOUTS['ip:127.0.0.1'] = time.time() + 60
guard.stop_login_guard_persistence()
assert guard._LOGIN_GUARD_PERSIST_THREAD is None
guard.enable_login_guard_persistence()
assert 'ip:127.0.0.1' in guard._LOGIN_LOCKOUTS
guard.stop_login_guard_persistence()
"""], env={**CHILD_ENV, "WEB_SCRCPY_DATA_DIR": directory, "INITIAL_ADMIN_PASSWORD": secrets.token_urlsafe(24)}, check=True)
