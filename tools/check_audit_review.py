"""Regression checks for audit pagination, retention and runtime file windows."""
import asyncio
import os
import tempfile
import time
import unittest
from pathlib import Path
from unittest.mock import patch

from app import logging_config, storage, storage_core
from app.services.audit_service import collect_audit_export


class AuditReview(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.enterContext(patch.dict(os.environ, {"INITIAL_ADMIN_PASSWORD": "Temporary-tests-only-19!",
                                               "WEB_SCRCPY_DATA_DIR": str(self.root)}))
        self.enterContext(patch.object(storage_core, "DATA_DIR", self.root))
        self.enterContext(patch.object(storage_core, "DB_PATH", self.root / "test.db"))
        self.enterContext(patch.object(logging_config, "DATA_DIR", self.root))
        self.enterContext(patch.object(logging_config, "LOG_FILE", self.root / "webscrcpy.log"))
        storage.init_db()

    def test_filter_before_paging_and_freeze_export(self):
        for i in range(3):
            storage.record_audit_event("alice", "login", f"needle {i}", ts=1700000000 + i)
        for _ in range(202):
            storage.audit("bob", "logout")
        filters = dict(keyword="NEEDLE", category="login", from_ts=1700000001, to_ts=1700000002)
        first = storage.query_audit_events(limit=1, with_total=True, **filters)
        self.assertEqual(first["total"], 2)
        older = storage.query_audit_events(before_id=first["next_before_id"], **filters)
        self.assertEqual(older["items"][0]["ts"], 1700000001)
        storage.record_audit_event("alice", "login", "needle new", ts=1700000002)
        filters["before_id"] = first["items"][0]["id"] + 1
        exported = asyncio.run(collect_audit_export(filters))
        self.assertEqual(exported, first["items"] + older["items"])

    def test_pruning_all_then_appending_preserves_chain(self):
        now = int(time.time())
        for age in (10, 9, 5):
            storage.record_audit_event("alice", "login", ts=now - age * 86400)
        self.assertEqual(storage.prune_audit_log_by_age(7, now), 2)
        self.assertTrue(storage.verify_audit_integrity()["ok"])
        self.assertEqual(storage.prune_audit_log_by_age(1, now), 1)
        result = storage.verify_audit_integrity()
        self.assertTrue(result["ok"])
        self.assertEqual(result["checked"], 0)
        self.assertEqual(result["pruned_count"], 3)
        storage.audit("alice", "logout")
        self.assertTrue(storage.verify_audit_integrity()["ok"])
        with storage.db_connect() as conn:
            conn.execute("UPDATE audit_log SET detail='changed'")
            conn.commit()
        result = storage.verify_audit_integrity()
        self.assertEqual(result["error"], "event_hash_mismatch")
        self.assertGreater(result["audit_id"], 0)

    def test_upgrade_and_independent_retention(self):
        storage.set_setting("log_retention_days", "15")
        self.assertEqual(storage.get_ui_settings()["runtime_retention_days"], 15)
        storage.set_setting("runtime_retention_days", "1")
        now = int(time.time())
        path = self.root / "webscrcpy.log.1"
        path.write_bytes(b"old")
        os.utime(path, (now - 172800,) * 2)
        storage.record_audit_event("alice", "login", ts=now - 172800)
        result = storage.run_log_retention(now, force=True)
        self.assertEqual((result["log_files"], result["audit_rows"]), (1, 0))

    def test_file_windows_and_rotation(self):
        path = self.root / "webscrcpy.log.1"
        expected = [f"line {i}" for i in range(2200)]
        path.write_bytes(("\r\n".join(expected) + "\r\n").encode())
        tail, _, meta = logging_config.runtime_log_snapshot(2000, segment=1)
        args = dict(segment=1, end=meta["next_end"], identity=meta["file_id"])
        older, _, _ = logging_config.runtime_log_snapshot(2000, **args)
        self.assertEqual(older + tail, expected)
        path.rename(path.with_suffix(".2"))
        path.write_text("new")
        with self.assertRaises(ValueError):
            logging_config.runtime_log_snapshot(2000, **args)
