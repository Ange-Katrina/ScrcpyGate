"""Isolated multi-viewer diagnostic persistence tests."""
import json
import time
from contextlib import closing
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

    def test_gap_diagnostics_round_trip_without_unlisted_fields(self):
        metrics = dict(displayGapMs=220, sourcePtsGapMs=34, gatewayGapMs=199, media='webrtc',
                       statsAgeMs=203, probeRttMs=30, receiveGapMs=208.2, openGapMs=205, browserDropped=0)
        self.rows = history.project([dict(seq=i, t=120+i, kind=k, data={**metrics, 'raw':'private', 'sdp':'private'})
                                     for i, k in enumerate(('stutter_mark', 'frame_gap'), 1)])
        self.save()
        rows = history.history('d', 's')['events']
        self.assertEqual([row['data'] for row in rows], [metrics, metrics])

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

    def test_export_keeps_one_snapshot_across_late_backfill(self):
        for start in range(2, 303, history.MAX_BATCH):
            self.rows = history.project([dict(seq=i, t=i, kind="rtc")
                                         for i in range(start, min(start + history.MAX_BATCH, 303))])
            self.save()
        page = history.history("d", "s")
        self.assertTrue(page["more"])
        self.assertEqual(len(page["events"]), 300)
        self.assertEqual(len(history.history("d", "s", 300)["events"]), 1)

        # WAL permits a second connection to commit while the export is reading.
        connect = history.connect
        with closing(connect()) as db:
            db.execute("PRAGMA journal_mode=WAL")
        commits = []

        def backfill(sql):
            if "FROM events WHERE sid=" in sql and not commits:
                self.rows = history.project([dict(seq=1, t=1, kind="frame_gap", level="warn")])
                with patch.object(history, "connect", connect):
                    self.save(seat="guest", username="viewer")
                commits.append(True)

        def reader():
            db = connect()
            db.set_trace_callback(backfill)
            return db

        with patch.object(history, "connect", reader):
            first = json.loads(history.export_json("d", "s"))
        self.assertEqual(commits, [True])
        self.assertEqual([e["t"] for e in first["events"]], list(range(2, 303)))
        self.assertEqual([s["entries"] for s in first["session"]["seats"]], [301])
        second = json.loads(history.export_json("d", "s"))
        self.assertEqual([e["t"] for e in second["events"]], list(range(1, 303)))
        self.assertEqual(sum(s["entries"] for s in second["session"]["seats"]), 302)
        self.assertEqual(second["events"][0]["seat"], "guest")
        self.assertIsNone(history.export_json("other", "s"))
        self.assertIsNone(history.export_json("d", ""))
        self.assertIsNone(history.export_json("d", "missing"))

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
