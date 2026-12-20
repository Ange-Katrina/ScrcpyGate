"""Normal input and lifetime contracts for the authenticated app boundary."""

import os
from pathlib import Path
import secrets
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

from app import alas_gateway, security


class BackendBoundaryChecks(unittest.TestCase):
    def test_csrf_accepts_only_matching_ascii_session_token(self):
        with patch.object(security, "get_current_session", return_value={"csrf_token": "valid-local-token"}):
            self.assertTrue(security.csrf_valid(None, "valid-local-token"))
            self.assertFalse(security.csrf_valid(None, "other-local-token"))
            self.assertFalse(security.csrf_valid(None, ""))
            self.assertFalse(security.csrf_valid(None, "书房"))

    def test_gateway_keeps_hard_caps_and_lazily_expires(self):
        self.addCleanup(alas_gateway.clear)
        alas_gateway.clear()
        with (
            patch.object(alas_gateway, "MAX_TICKETS", 2),
            patch.object(alas_gateway, "MAX_GATEWAY_SESSIONS", 1),
            patch.object(alas_gateway, "time") as clock,
        ):
            clock.time.return_value = 100
            first, second, third = [
                alas_gateway.issue_ticket(session_id=username + "-session", username=username, role="user")
                for username in ("first", "second", "third")
            ]
            self.assertIsNone(alas_gateway.redeem_ticket(first))
            old = alas_gateway.redeem_ticket(second)
            self.assertEqual(alas_gateway.get_context_session(old.context_id, old.gateway_id).username, "second")
            self.assertEqual(alas_gateway.cookie_name("书房"), "")
            self.assertIsNone(alas_gateway.redeem_ticket(second))
            current = alas_gateway.redeem_ticket(third)
            self.assertIsNone(alas_gateway.get_session(old.gateway_id))
            self.assertEqual(alas_gateway.get_session(current.gateway_id).username, "third")
            clock.time.return_value = current.expires_at
            self.assertIsNone(alas_gateway.get_session(current.gateway_id))

    def test_real_asgi_and_deployment_entrypoints(self):
        env = {key: os.environ[key] for key in ("SYSTEMROOT", "APPDATA") if os.name == "nt" and key in os.environ}
        with tempfile.TemporaryDirectory() as directory:
            env.update(WEB_SCRCPY_DATA_DIR=directory, LOG_LEVEL="ERROR", PUBLIC_BASE_URL="https://app.example.test",
                       INITIAL_ADMIN_PASSWORD=secrets.token_urlsafe(24))
            bad_command = subprocess.run([sys.executable, "-m", "app.cli", "not-a-command"], env=env,
                                         capture_output=True, check=False)
            self.assertEqual(bad_command.returncode, 2)
            self.assertEqual(list(Path(directory).iterdir()), [])
            subprocess.run([sys.executable, "-m", "tools.check_backend_boundaries"], env=env, check=True)


def _exercise_entrypoints():
    from starlette.testclient import TestClient

    from app import deployment, storage
    from app.application import app

    with patch.dict(os.environ, ALAS_EMBED_ORIGIN="https://alas.example.test:443"):
        deployment.prepare()
    for origin in ("https://app.example.test:443", "alas.example.test"):
        try:
            with patch.dict(os.environ, ALAS_EMBED_ORIGIN=origin):
                deployment.prepare()
        except ValueError as error:
            assert "ALAS_EMBED_ORIGIN" in str(error)
        else:
            raise AssertionError("invalid gateway configuration was accepted")

    storage.init_db()
    password = secrets.token_urlsafe(24)
    storage.upsert_user("viewer", password, "user")
    device_id = storage.create_device("Lab tablet", "192.0.2.40:5555")
    storage.upsert_device("旧设备编号", "Legacy tablet", "192.0.2.41:5555")
    storage.set_permission("viewer", device_id, True, False)
    public_id = storage.public_device_id(device_id)
    assert storage.resolve_device_ref(public_id) == device_id
    with patch.object(storage, "public_device_id", side_effect=AssertionError("not an opaque reference")):
        assert storage.resolve_device_ref(device_id) == device_id
        assert storage.resolve_device_ref("旧设备编号") == "旧设备编号"
        assert storage.resolve_device_ref("未配置的设备") is None

    base_url = "https://app.example.test"
    client = TestClient(app, base_url=base_url, client=("127.0.0.1", 1234))
    try:
        assert client.get("/healthz").status_code == 200
        assert client.get("/api/me").status_code == 401
        response = client.post(
            "/api/auth/login", json={"username": "viewer", "password": password},
            headers={"origin": base_url, "content-type": "Application/JSON; Charset=UTF-8"},
        )
        assert response.status_code == 200, response.status_code
        csrf = response.json()["csrf_token"]
        assert client.get("/api/me").json()["csrf_token"] == csrf
        response = client.get("/api/workbench/snapshot", params={"device_id": public_id})
        assert response.status_code == 200 and response.json()["selected_device_id"] == public_id
        storage.create_user_notification("viewer", "account_updated", data={"actor": "admin"})
        read_headers = {"x-csrf-token": csrf}
        assert client.post("/api/notifications/read", json={"all": True}).status_code == 400
        assert client.post("/api/notifications/read", json={"all": "false"}, headers=read_headers).status_code == 400
        assert client.get("/api/notifications").json()["unread"] == 1
        marked = client.post("/api/notifications/read", json={"all": True}, headers=read_headers)
        assert marked.status_code == 200 and marked.json()["marked"] == 1

        # Gateway switching does not invalidate ordinary main-site operations;
        # its separate hostname redeems an ordinary device-scoped ticket.
        storage.upsert_user_alas_binding("viewer", "alpha", False, False, device_id=device_id)
        with patch.dict(os.environ, ALAS_EMBED_ORIGIN="https://alas.example.test"):
            assert client.get("/alas/embed/proxy/").status_code == 404
            sid = client.cookies.get(security.session_cookie_name())
            ticket = alas_gateway.issue_ticket(session_id=sid, username="viewer", role="user",
                                               config_name="alpha", device_id=device_id)
            response = client.get("https://alas.example.test/alas/gateway", params={"ticket": ticket},
                                  follow_redirects=False)
            assert response.status_code == 303, response.status_code
            assert "sg_ctx=" in response.headers["location"] and "ticket=" not in response.headers["location"]
    finally:
        client.close()


if __name__ == "__main__":
    _exercise_entrypoints()
