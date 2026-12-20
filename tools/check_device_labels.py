"""Check that ordinary device labels contain names, not ADB targets."""

import os
import secrets
import subprocess
import sys
import tempfile
import unittest

from app.device_labels import DEFAULT_DEVICE_LABEL, public_device_label


class DeviceLabelChecks(unittest.TestCase):
    def test_neutral_fallback_for_legacy_endpoint_labels(self):
        for label in ("192.0.2.15:5555", "[2001:db8::10]:5555", "old-adb.example.test:5555", "::1"):
            with self.subTest(label=label):
                self.assertEqual(public_device_label(label), DEFAULT_DEVICE_LABEL)
        self.assertEqual(public_device_label("Serial-Example", address="serial-example"), DEFAULT_DEVICE_LABEL)
        self.assertEqual(public_device_label("legacy-id", device_id="legacy-id"), DEFAULT_DEVICE_LABEL)
        self.assertEqual(public_device_label("Lab tablet: spare"), "Lab tablet: spare")

    def test_real_viewer_admin_and_notification_routes(self):
        # Isolate configuration and the SQLite database from the test runner.
        env = {key: os.environ[key] for key in ("SYSTEMROOT", "APPDATA") if os.name == "nt" and key in os.environ}
        with tempfile.TemporaryDirectory() as directory:
            subprocess.run(
                [sys.executable, "-m", "tools.check_device_labels"],
                env={**env, "WEB_SCRCPY_DATA_DIR": directory, "LOG_LEVEL": "ERROR",
                     "PUBLIC_BASE_URL": "https://app.example.test",
                     "INITIAL_ADMIN_PASSWORD": secrets.token_urlsafe(24)},
                check=True,
            )


def _exercise_routes():
    from contextlib import ExitStack
    from unittest.mock import patch

    from starlette.testclient import TestClient

    from app import storage
    from app.application import app
    from app.routers import admin_access
    from app.services import push_service

    storage.init_db()
    password = secrets.token_urlsafe(24)
    storage.upsert_user("operator", password, "admin")
    storage.upsert_user("viewer", password, "user", qq="10000")
    base_url = "https://app.example.test"
    with ExitStack() as stack:
        admin = TestClient(app, base_url=base_url, client=("127.0.0.1", 1234))
        viewer = TestClient(app, base_url=base_url, client=("127.0.0.1", 1234))
        stack.callback(admin.close)
        stack.callback(viewer.close)
        # Keep ADB and push delivery offline; use the real HTTP, auth and DB handling.
        stack.enter_context(patch.object(admin_access.adb_monitor, "reconnect_device", return_value={}))
        for client, username in [(admin, "operator"), (viewer, "viewer")]:
            response = client.post("/api/auth/login", json={"username": username, "password": password},
                                   headers={"origin": base_url})
            assert response.status_code == 200, response.status_code
            client.headers["x-csrf-token"] = response.json()["csrf_token"]

        endpoint = "192.0.2.22:5555"
        response = admin.put("/api/admin/devices", json={"address": endpoint})
        assert response.status_code == 200, response.status_code
        unlabeled = response.json()["device_id"]
        assert storage.get_device(unlabeled)["name"] == DEFAULT_DEVICE_LABEL
        legacy_endpoint = "[2001:db8::22]:5555"
        legacy = storage.create_device(legacy_endpoint, legacy_endpoint)
        friendly = storage.create_device("Lab tablet", "adb.example.test:5555")
        private = storage.create_device("Unassigned tablet", "192.0.2.23:5555")
        for device_id in (unlabeled, legacy, friendly):
            response = admin.put("/api/admin/permissions", json={
                "username": "viewer", "device_id": storage.public_device_id(device_id), "can_view": True,
            })
            assert response.status_code == 200, response.status_code
        for device_id, config in [(legacy, "legacy"), (friendly, "friendly")]:
            storage.upsert_user_alas_binding("viewer", config, False, False, device_id=device_id)

        for path in ("/api/devices", "/api/workbench/snapshot"):
            response = viewer.get(path)
            assert response.status_code == 200, response.status_code
            rows = {item["id"]: item for item in response.json()["devices"]}
            assert storage.public_device_id(private) not in rows
            assert rows[storage.public_device_id(friendly)]["display_name"] == "Lab tablet"
            for device_id in (unlabeled, legacy):
                record = rows[storage.public_device_id(device_id)]
                assert record["name"] == record["display_name"] == DEFAULT_DEVICE_LABEL
                assert "address" not in record and "real_device_id" not in record

        response = viewer.get("/api/alas/configs")
        assert response.status_code == 200, response.status_code
        labels = {item["config_name"]: item["device_name"] for item in response.json()["configs"]}
        assert labels == {"legacy": DEFAULT_DEVICE_LABEL, "friendly": "Lab tablet"}, labels
        assert viewer.get("/api/admin/devices").status_code == 403
        rows = {item["id"]: item for item in admin.get("/api/admin/devices").json()["devices"]}
        assert rows[unlabeled]["address"] == endpoint
        assert rows[legacy]["address"] == rows[legacy]["name"] == legacy_endpoint
        assert rows[friendly]["name"] == "Lab tablet"

        # Old inbox rows had only a label; this endpoint may have been deleted.
        storage.create_user_notification("viewer", "device_unavailable", data={"device": "old-adb.example.test:5555"})
        items = viewer.get("/api/notifications").json()["items"]
        details = [item["data"]["detail"] for item in items if item["kind"] == "permission_changed"]
        assert sorted(details) == sorted([DEFAULT_DEVICE_LABEL, DEFAULT_DEVICE_LABEL, "Lab tablet"]), details
        assert any(item["kind"] == "device_unavailable" and item["data"]["device"] == DEFAULT_DEVICE_LABEL
                   for item in items)

        with (
            patch.object(push_service, "load_config", return_value={"enabled": True, "events": ["device_offline"]}),
            patch.object(push_service, "_send") as send,
        ):
            push_service.queue_device_offline(legacy, legacy_endpoint, 1)
            push_service._enqueue("historical-alert", "viewer", "device_offline", {"device": "past-adb.test:5555"})
            push_service.deliver_pending()
            assert [call.args[1]["device"] for call in send.call_args_list] == [DEFAULT_DEVICE_LABEL] * 2


if __name__ == "__main__":
    _exercise_routes()
