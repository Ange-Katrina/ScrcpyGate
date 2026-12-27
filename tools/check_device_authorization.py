"""Check authorization contracts against a fresh local SQLite database."""
import sqlite3
import tempfile
import unittest
from contextlib import closing
from pathlib import Path
from unittest.mock import patch

from fastapi import HTTPException

from app import storage, storage_schema
from app.services.alas_service import alas_binding_for_user, public_user_alas_bindings, require_alas_binding


class DeviceAuthorizationChecks(unittest.TestCase):
    def setUp(self):
        directory = self.enterContext(tempfile.TemporaryDirectory())
        path = Path(directory) / "test.db"

        def connect():
            db = sqlite3.connect(path)
            db.row_factory = sqlite3.Row
            return closing(db)

        self.enterContext(patch.object(storage, "db_connect", connect))
        with connect() as db:
            storage_schema.create_base_schema(db)
            storage_schema.ensure_compatibility_schema(db)
            db.executemany(
                "INSERT INTO users(username,password_hash,role,created_at) VALUES(?,'-',?,'now')",
                [('alice', 'user'), ('bob', 'user'), ('root', 'admin')],
            )
            db.commit()
        self.user = dict(storage.get_user("alice"))
        self.a = storage.create_device("A", "test-a")
        self.b = storage.create_device("B", "test-b")

    def test_control_scope(self):
        storage.set_permission("alice", self.a, True, True)
        storage.set_permission("bob", self.b, True, True)
        self.assertTrue(storage.acquire_lock(self.b, "bob", "b")["ok"])
        self.assertFalse(storage.user_can("alice", self.b, "view"))
        self.assertFalse(storage.acquire_lock(self.b, "alice", "a", force=True)["ok"])
        self.assertTrue(storage.renew_lock(self.b, "bob", "b"))
        self.assertFalse(storage.user_can("alice", self.a, "unknown"))

    def test_downgrade(self):
        for bulk in (True, False):
            storage.set_permission("alice", self.a, True, True)
            self.assertTrue(storage.acquire_lock(self.a, "alice", "a")["ok"])
            if bulk:
                storage.replace_user_permissions("alice", [{"device_id": self.a, "can_view": True}], None)
            else:
                storage.set_permission("alice", self.a, True, False)
            self.assertIsNone(storage.get_lock(self.a))
            self.assertFalse(storage.renew_lock(self.a, "alice", "a"))
            self.assertFalse(storage.acquire_lock(self.a, "alice", "a", force=True)["ok"])
            self.assertTrue(storage.user_can("alice", self.a, "view"))

    def test_disabled_device(self):
        self.assertTrue(storage.acquire_lock(self.a, "root", "admin")["ok"])
        storage.upsert_device(self.a, "A", "test-a", enabled=False)
        self.assertIsNone(storage.get_lock(self.a))
        self.assertFalse(storage.acquire_lock(self.a, "root", "admin")["ok"])

    def test_binding_scope(self):
        for device in (self.a, self.b):
            storage.set_permission("alice", device, True, False)
        storage.upsert_user_alas_binding_with_view("alice", "alpha", False, False, True, self.a)
        storage.upsert_user_alas_binding_with_view("bob", "beta", True, True, True, self.a, grant_view=True)
        self.assertIsNone(alas_binding_for_user(self.user, config_name="beta", device_id=self.a))
        self.assertIsNone(alas_binding_for_user(self.user, config_name="alpha", device_id=self.b))
        for operation in ("run", "edit"):
            with self.assertRaises(HTTPException) as error:
                require_alas_binding(self.user, config_name="alpha", device_id=self.a, **{operation: True})
            self.assertEqual(error.exception.status_code, 403)
        storage.delete_user_alas_binding("alice", "alpha")
        self.assertTrue(storage.user_can("alice", self.a, "view"))

    def test_shared_config_survives_upgrade_and_restart(self):
        storage.upsert_user_alas_binding_with_view("root", "alas", True, True, True, self.a)
        with storage.db_connect() as db:
            db.execute("CREATE UNIQUE INDEX ux_user_alas_configs_config_owner ON user_alas_configs(config_key)")
            db.commit()
            storage._migrate_user_alas_configs(db)
        storage.replace_user_permissions("alice", [], [dict(config_name="alas", device_id=self.a, grant_view=True)])
        storage.upsert_user_alas_binding_with_view("bob", "alas", True, False, True, self.a, grant_view=True)
        with storage.db_connect() as db:
            storage._migrate_user_alas_configs(db)
        self.assertEqual(len(storage.list_user_alas_bindings(device_id=self.a)), 3)
        admin = dict(storage.get_user("root"))
        self.assertEqual(len(public_user_alas_bindings(admin, self.a)), 1)
        self.assertEqual(alas_binding_for_user(admin, device_id=self.a)["username"], "root")
        self.assertFalse(storage.user_can("alice", self.a, "control"))
        self.assertIsNone(alas_binding_for_user(self.user, device_id=self.b))
        with self.assertRaises(HTTPException):
            require_alas_binding(self.user, device_id=self.a, config_name="alas", edit=True)
        storage.upsert_user_alas_binding("alice", "ALAS", False, False, device_id=self.a)
        storage.upsert_user_alas_binding_with_view("bob", "alas", True, True, True, self.a)
        self.assertFalse(storage.get_user_alas_binding("alice", "alas")["can_edit"])
        self.assertTrue(storage.get_user_alas_binding("root", "alas")["can_edit"])
        storage.delete_user_alas_binding("alice", "alas")
        self.assertFalse(storage.user_can("alice", self.a, "view"))
        self.assertTrue(storage.user_can("bob", self.a, "view"))
        self.assertTrue(storage.get_user_alas_binding("bob", "alas")["can_edit"])
        self.assertEqual(len(storage.list_user_alas_bindings(device_id=self.a)), 2)

    def test_shared_config_rejects_cross_device_and_rolls_back(self):
        storage.upsert_user_alas_binding_with_view("root", "alas", True, True, True, self.a)
        storage.upsert_user_alas_binding_with_view("alice", "alas", False, False, True, self.a, grant_view=True)
        with self.assertRaises(storage.AlasConfigDeviceConflict):
            storage.replace_user_permissions("alice", [], [dict(config_name="ALAS", device_id=self.b, grant_view=True)])
        with self.assertRaises(storage.AlasConfigDeviceConflict):
            storage.upsert_user_alas_binding_with_view("bob", "alas", True, True, True, self.b, grant_view=True)
        self.assertFalse(storage.user_can("bob", self.b, "view"))
        self.assertEqual(storage.get_user_alas_binding("alice", "alas")["device_id"], self.a)
        self.assertTrue(storage.user_can("alice", self.a, "view"))

    def test_inherited_view(self):
        rows = [dict(config_name=name, device_id=self.a, grant_view=True) for name in ("alpha", "other")]
        storage.replace_user_permissions("alice", [], rows)
        self.assertFalse(storage.get_user_alas_binding("alice", "alpha")["can_run"])
        self.assertFalse(storage.user_can("alice", self.a, "control"))
        views = [dict(device_id=self.a, can_view=True)]
        storage.replace_user_permissions("alice", views, rows[:1])
        self.assertTrue(storage.user_can("alice", self.a, "view"))
        result = storage.replace_user_permissions("alice", views, [])
        self.assertFalse(storage.user_can("alice", self.a, "view"))
        self.assertEqual(result["device_permissions"], 0)

    def test_expiry_during_control(self):
        storage.set_permission("alice", self.a, True, True)
        storage.upsert_user_alas_binding_with_view("alice", "alpha", True, True, True, self.a)
        self.assertTrue(storage.acquire_lock(self.a, "alice", "a")["ok"])
        with storage.db_connect() as db:
            db.execute("UPDATE users SET expires_at=1 WHERE username='alice'")
            db.commit()
        self.assertFalse(storage.renew_lock(self.a, "alice", "a"))
        self.assertIsNone(storage.get_lock(self.a))
        self.assertFalse(storage.user_can("alice", self.a, "view"))
        self.assertIsNone(alas_binding_for_user(self.user, config_name="alpha"))

    def test_move_reclaims_only_inherited_view(self):
        for device in (self.a, self.b):
            storage.upsert_user_alas_binding_with_view("alice", "alpha", True, False, True, device, grant_view=True)
        self.assertFalse(storage.user_can("alice", self.a, "view"))
        self.assertTrue(storage.user_can("alice", self.b, "view"))
        self.assertFalse(storage.user_can("alice", self.b, "control"))
        storage.set_permission("alice", self.b, False, False)
        self.assertIsNone(alas_binding_for_user(self.user))
        self.assertIsNone(alas_binding_for_user(self.user, config_name="alpha"))

    def test_invalid_grant_rolls_back(self):
        storage.set_permission("alice", self.a, True, False)
        with self.assertRaises(ValueError):
            storage.replace_user_permissions("alice", [dict(device_id=self.b, can_view=True, can_control=2)], [])
        self.assertTrue(storage.user_can("alice", self.a, "view"))
        self.assertFalse(storage.user_can("alice", self.b, "view"))
