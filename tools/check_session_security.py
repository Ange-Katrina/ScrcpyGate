"""Session lifecycle regression checks using only synthetic data."""
import os
import secrets
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import AsyncMock, patch

from starlette.responses import Response

from app import alas_gateway, security
from app.account_access import UserConnectionRegistry
from app.services.domain_helpers import clear_session_cookie, set_session_cookie
from app.storage_core import session_token_hash


# Preserve Winsock and the Python user site without inheriting operator settings.
CHILD_ENV = {k: os.environ[k] for k in ("SYSTEMROOT", "APPDATA") if os.name == "nt" and k in os.environ}


class SessionSecurity(unittest.IsolatedAsyncioTestCase):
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
