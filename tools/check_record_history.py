"""Isolated multi-viewer diagnostic persistence tests."""
import time
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import patch

from app import record_history as history


class HistoryTests(TestCase):
    def setUp(self):
        directory = TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        data = patch.object(history.storage, "DATA_DIR", Path(directory.name))
        data.start()
        self.addCleanup(data.stop)
        now = time.time()
        self.meta = dict(id="s", seat="owner", username="admin", owner="admin", device="d",
                         started=now, expires=now + 900, stopped=0)
        self.rows = history.project([dict(seq=1, t=123, kind="rtc", level="warn",
                                          data=dict(rttMs=22, sdp="private", token="private"))])

    def save(self, **changes):
        return history.append({**self.meta, **changes}, "127.0.0.1", "stream", self.rows, "recording")

    def test_duplicate_upload_and_device_scope(self):
        self.save()
        self.save()
        self.save(seat="guest", username="viewer")
        history.finish("s", "guest")
        self.save(seat="guest", username="viewer")
        result = history.history("d", "s")
        self.assertEqual(len(result["events"]), 2)
        self.assertEqual(result["events"][0]["data"], {"rttMs": 22})
        seats = {s["seat"]: s for s in result["sessions"][0]["seats"]}
        self.assertEqual(seats["guest"]["status"], "left")
        self.assertEqual(seats["owner"]["issues"], 1)
        self.assertEqual(seats["owner"]["ip"], "127.0.0.1")
        self.assertFalse(history.history("other", "s")["sessions"])

    def test_delete_blocks_late_batch(self):
        self.save()
        self.assertFalse(history.delete("d", "s"))
        history.finish("s")
        self.assertFalse(history.delete("other", "s"))
        self.assertTrue(history.delete("d", "s"))
        with self.assertRaises(ValueError):
            self.save(stopped=time.time())
        self.assertFalse(history.history("d")["sessions"])

    def test_limits_and_expiry(self):
        with self.assertRaises(ValueError):
            history.project([{}] * (history.MAX_BATCH + 1))
        with patch.object(history, "MAX_BYTES", 1), self.assertRaises(ValueError):
            self.save()
        self.save()
        with patch.object(time, "time", return_value=time.time() + history.KEEP + 1):
            history.purge()
        self.assertFalse(history.history("d")["sessions"])
