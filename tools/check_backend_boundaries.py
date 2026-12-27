"""Normal input and lifetime contracts for the authenticated app boundary."""

import os
from pathlib import Path
import secrets
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

from app import security


class BackendBoundaryChecks(unittest.TestCase):
    def test_csrf_accepts_only_matching_ascii_session_token(self):
        with patch.object(security, "get_current_session", return_value={"csrf_token": "valid-local-token"}):
            self.assertTrue(security.csrf_valid(None, "valid-local-token"))
            self.assertFalse(security.csrf_valid(None, "other-local-token"))
            self.assertFalse(security.csrf_valid(None, ""))
            self.assertFalse(security.csrf_valid(None, "书房"))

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

    deployment.prepare()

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

    finally:
        client.close()


if __name__ == "__main__":
    _exercise_entrypoints()
