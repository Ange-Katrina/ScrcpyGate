"""Maintenance must not erase the live log or include unrelated files in exports."""
import io
import os
import tempfile
import unittest
import zipfile
from pathlib import Path
from unittest.mock import patch

from app import logging_config
from app.services.log_export_service import LogExportError, build_log_archive
from app.services.log_storage_service import clean_retired, disk_usage


class LogStorageTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.enterContext(patch.object(logging_config, "_refresh_paths"))
        self.enterContext(patch.object(logging_config, "LOG_FILE", self.root / "webscrcpy.log"))
        self.enterContext(patch("app.storage.readonly_db_connect", side_effect=OSError))
        self.live = self.root / "webscrcpy.log"
        self.live.write_bytes(b"live")
        self.retired = self.root / "webscrcpy.log.1"
        self.retired.write_bytes(b"old")
        self.secret = self.root / "webscrcpy.log.bak"
        self.secret.write_bytes(b"private")

    def test_scope(self):
        report = disk_usage()
        self.assertEqual((report["active_bytes"], report["rotated_bytes"], report["rotated_count"]), (4, 3, 1))
        self.assertIsNone(report["audit_bytes"])
        self.live.write_bytes(b"still writing")
        self.assertEqual(clean_retired(report["snapshot"]), {"removed": 1, "removed_bytes": 3, "failed": 0})
        self.assertEqual(self.live.read_bytes(), b"still writing")
        self.assertEqual(self.secret.read_bytes(), b"private")
        self.assertFalse(self.retired.exists())

    def test_rotation_invalidates_confirmation(self):
        snapshot = disk_usage()["snapshot"]
        self.retired.rename(self.root / "webscrcpy.log.2")
        self.retired.write_bytes(b"new")
        with self.assertRaises(LogExportError):
            clean_retired(snapshot)
        self.assertEqual(disk_usage()["rotated_count"], 2)

    def test_runtime_export_excludes_database_and_prevents_cleanup(self):
        artifact = build_log_archive(audit_consistent=False, runtime_only=True)
        try:
            with self.assertRaises(LogExportError):
                clean_retired(disk_usage()["snapshot"])
            with zipfile.ZipFile(io.BytesIO(b"".join(artifact.chunks()))) as archive:
                self.assertEqual(set(archive.namelist()), {
                    "manifest.json", "runtime/webscrcpy.log", "runtime/webscrcpy.log.1",
                })
        finally:
            artifact.close()

    def test_links_are_never_deleted_or_exported(self):
        link = self.root / "webscrcpy.log.2"
        os.link(self.secret, link)
        with self.assertRaises(LogExportError):
            build_log_archive(audit_consistent=False, runtime_only=True)
        clean_retired(disk_usage()["snapshot"])
        self.assertTrue(link.exists())
        self.assertEqual(self.secret.read_bytes(), b"private")
