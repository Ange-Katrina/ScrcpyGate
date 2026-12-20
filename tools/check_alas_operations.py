"""Operator form and control regressions. No credentials, network or running Runtime needed."""
from contextlib import closing
from pathlib import Path
import sqlite3
import tempfile
import unittest
from unittest.mock import patch

from fastapi import FastAPI
from fastapi.testclient import TestClient

from app import alas, storage
from app.routers import admin_alas


class AlasOperationsTests(unittest.TestCase):
    def setUp(self):
        path = Path(self.enterContext(tempfile.TemporaryDirectory())) / "settings.sqlite"
        def connect():
            db = sqlite3.connect(path)
            db.row_factory = sqlite3.Row
            return closing(db)
        self.enterContext(patch.object(storage, "db_connect", connect))
        with connect() as db:
            db.execute("CREATE TABLE settings(key TEXT PRIMARY KEY,value TEXT NOT NULL)")
        self.original = {"alas_enabled": "false", "alas_base_url": "http://old:22267",
                         "alas_token": "test-old-value", "alas_current_config": "alpha"}
        storage.set_settings(self.original)
        self.enterContext(patch.object(admin_alas.security, "verify_csrf"))
        self.enterContext(patch.object(admin_alas.security, "require_admin", return_value={"username": "admin"}))
        self.enterContext(patch.object(admin_alas, "runtime_for"))
        self.enterContext(patch.object(admin_alas, "clear_alas_status_cache"))
        self.enterContext(patch.object(admin_alas, "admin_alas_payload", return_value={}))
        self.enterContext(patch.object(admin_alas, "audit_request"))
        self.enterContext(patch.object(alas, "resolve_base_url", side_effect=lambda url: url))
        self.cleanup_legacy = self.enterContext(patch.object(storage, "_clear_legacy_alas_token_safely", return_value=False))
        app = FastAPI()
        app.include_router(admin_alas.router)
        self.client = self.enterContext(TestClient(app))

    def persisted(self):
        with storage.db_connect() as db:
            return dict(db.execute("SELECT key,value FROM settings"))

    def test_rejected_save_changes_nothing(self):
        for invalid in ({"default_config": "template-copy"}, {"api_token": "not a token"},
                        {"workbench_alas_visible": "typo"}, {"clear_token": "typo"}):
            with self.subTest(invalid=invalid):
                response = self.client.put("/api/admin/alas", json={
                    "enabled": True, "base_url": "http://new:22267", **invalid,
                })
                self.assertEqual(response.status_code, 400)
                self.assertEqual(self.persisted(), self.original)
        self.cleanup_legacy.assert_not_called()

    def test_failed_encryption_preserves_old_endpoint(self):
        with patch.object(alas.alas_secrets, "encrypt_token", side_effect=alas.alas_secrets.AlasTokenError("test")):
            response = self.client.put("/api/admin/alas", json={"enabled": True, "base_url": "http://new:22267",
                                                                 "api_token": "new-test-value"})
        self.assertEqual(response.status_code, 400)
        self.assertEqual(self.persisted(), self.original)

    def test_successful_save_then_clear_keeps_legacy_recovery(self):
        with patch.object(alas.alas_secrets, "encrypt_token", return_value="test-encrypted-value"):
            response = self.client.put("/api/admin/alas", json={"base_url": "http://new:22267", "api_token": "test"})
        self.assertEqual(response.status_code, 200)
        self.assertEqual(storage.get_setting("alas_base_url"), "http://new:22267")
        self.assertEqual(storage.get_setting("alas_token"), "test-encrypted-value")
        storage.set_setting(storage.LEGACY_ALAS_TOKEN_PENDING_SETTING, "true")
        response = self.client.put("/api/admin/alas", json={"default_config": "beta", "clear_token": True})
        self.assertEqual(response.status_code, 200)
        self.assertEqual(storage.get_setting("alas_current_config"), "beta")
        self.assertEqual(storage.get_setting("alas_token"), "")
        self.assertEqual(storage.get_setting(storage.LEGACY_ALAS_TOKEN_PENDING_SETTING), "")
        self.assertEqual(storage.get_setting(storage.LEGACY_ENV_MIGRATED_SETTING), "true")
        self.cleanup_legacy.assert_called_once()

    def control(self, action):
        response = self.client.post("/api/admin/alas/toggle", json={"config": "alpha", "action": action})
        self.assertEqual(response.status_code, 200)
        return response.json()

    def test_toggle_requires_unambiguous_status(self):
        for status in ({"ok": False, "status": "disconnected", "error": "ALAS API unreachable"},
                       {"ok": True, "status": "starting"}, {"ok": True, "status": "running", "config": "beta"}):
            with self.subTest(status=status), \
                    patch.object(alas, "status_for_config", return_value={"config": "alpha", **status}), \
                    patch.object(alas, "request_api") as api:
                self.assertFalse(self.control("toggle")["ok"])
                api.assert_not_called()

    def test_successful_toggle_keeps_direction(self):
        for status, action in (("running", "stop"), ("idle", "restart"), ("stopped", "restart"), ("error", "restart")):
            with self.subTest(status=status), \
                    patch.object(alas, "status_for_config", return_value={"ok": True, "config": "alpha", "status": status}), \
                    patch.object(alas, "request_api", return_value=({"ok": True}, 200, None)) as api:
                self.assertEqual(self.control("toggle")["action"], action)
                self.assertEqual([call.args[0] for call in api.call_args_list], [action])

    def test_legacy_restart_requires_successful_stop(self):
        unsupported = (None, 404, "not supported")
        for failure in ((None, 502, "ALAS API unreachable"), ({"ok": False}, 200, None)):
            with self.subTest(failure=failure), \
                    patch.object(alas, "request_api", side_effect=[unsupported, failure, ({}, 200, None)]) as api:
                self.assertFalse(self.control("restart")["ok"])
                self.assertEqual([call.args[0] for call in api.call_args_list], ["restart", "stop"])
        with patch.object(alas, "status_for_config", return_value={"ok": True}), \
                patch.object(alas, "request_api", side_effect=[unsupported, ({}, 200, None), ({}, 200, None)]) as api:
            self.assertTrue(self.control("restart")["ok"])
            self.assertEqual([call.args[0] for call in api.call_args_list], ["restart", "stop", "start"])


if __name__ == "__main__":
    unittest.main()
