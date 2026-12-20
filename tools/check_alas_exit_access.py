"""Local authorization contract for a deferred ALAS restart."""

import sqlite3
import tempfile
import unittest
from contextlib import closing
from pathlib import Path
from unittest.mock import patch

from app import storage, storage_schema
from app.services import alas_exit_guard


class ExitGuardAccessChecks(unittest.TestCase):
    def setUp(self):
        directory = Path(self.enterContext(tempfile.TemporaryDirectory()))
        def connect():
            db = sqlite3.connect(directory / "test.db")
            db.row_factory = sqlite3.Row
            return closing(db)

        self.enterContext(patch.object(storage, "db_connect", connect))
        with connect() as db:
            storage_schema.create_base_schema(db)
            storage_schema.ensure_compatibility_schema(db)
            db.execute("INSERT INTO users(username,password_hash,role,created_at) VALUES('viewer','-','user','now')")
            db.commit()
        self.device = storage.create_device("Lab tablet", "198.51.100.5:5555")
        storage.set_permission("viewer", self.device, True, False)
        storage.upsert_user_alas_binding("viewer", "alpha", True, False, device_id=self.device)
        self.check = self.enterContext(patch.object(
            alas_exit_guard.alas, "status_for_config", return_value={"ok": True, "config": "alpha", "status": "stopped"}
        ))
        self.restart = self.enterContext(patch.object(alas_exit_guard.alas, "control_for_config", return_value={"ok": True}))

    def test_bound_viewer_with_run_grant_can_restart(self):
        self.assertEqual(alas_exit_guard._restart_stopped_configs("viewer"), ["alpha"])
        self.restart.assert_called_once_with("restart", "alpha")

    def test_disabled_device_never_restarts(self):
        storage.update_device(self.device, "Lab tablet", "198.51.100.5:5555", enabled=False)
        self.assertEqual(alas_exit_guard._restart_stopped_configs("viewer"), [])
        self.check.assert_not_called()
        self.restart.assert_not_called()

    def test_status_must_confirm_the_same_configuration(self):
        self.check.return_value = {"ok": True, "config": "other", "status": "stopped"}
        self.assertEqual(alas_exit_guard._restart_stopped_configs("viewer"), [])
        self.restart.assert_not_called()
