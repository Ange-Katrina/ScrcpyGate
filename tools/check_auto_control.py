"""Exercise automatic control acquisition against SQLite and the control WebSocket."""
import asyncio
import json
import sqlite3
import tempfile
import unittest
from contextlib import closing
from pathlib import Path
from unittest.mock import AsyncMock, patch

from app import mirror_websocket, storage


class AutomaticControlChecks(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        database = Path(directory.name) / "control.sqlite"

        def connect():
            db = sqlite3.connect(database)
            db.row_factory = sqlite3.Row
            return closing(db)

        with connect() as db:
            db.executescript("""
                CREATE TABLE users(username TEXT PRIMARY KEY, enabled INTEGER, expires_at INTEGER, role TEXT);
                CREATE TABLE devices(id TEXT PRIMARY KEY, enabled INTEGER);
                INSERT INTO devices VALUES ('device',1);
                CREATE TABLE user_devices(username TEXT, device_id TEXT, can_view INTEGER, can_control INTEGER);
                INSERT INTO user_devices VALUES ('alice','device',1,1);
                INSERT INTO users VALUES ('alice',1,NULL,'user'), ('bob',1,NULL,'admin');
                CREATE TABLE control_locks(device_id TEXT PRIMARY KEY, username TEXT, client_id TEXT,
                                           acquired_at INTEGER, expires_at INTEGER);
            """)
        self.enterContext(patch.object(storage, "db_connect", connect))
        self.enterContext(patch.object(storage, "readonly_db_connect", connect))

    async def test_feedback_lookup_neither_revives_nor_removes_expired_or_unusable_lease(self):
        clock = self.enterContext(patch.object(storage, "now_ts", return_value=1000))
        self.assertTrue(storage.acquire_lock("device", "alice", "channel", ttl_seconds=30)["ok"])
        self.assertEqual(storage.active_control_owner("device"), ("alice", "channel"))
        self.assertIsNone(storage.active_control_owner("other-device"))
        clock.return_value = 1031
        self.assertIsNone(storage.active_control_owner("device"))
        clock.return_value = 1000
        # The read didn't delete the row: no lease mutations during feedback selection.
        self.assertEqual(storage.active_control_owner("device"), ("alice", "channel"))
        for statement in ("UPDATE user_devices SET can_control=0", "UPDATE devices SET enabled=0",
                          "UPDATE users SET expires_at=1000", "UPDATE control_locks SET client_id='http'"):
            with self.subTest(statement=statement), storage.db_connect() as db:
                db.execute(statement)
                db.commit()
                self.assertIsNone(storage.active_control_owner("device"))
                db.executescript("""
                    UPDATE user_devices SET can_control=1;
                    UPDATE devices SET enabled=1;
                    UPDATE users SET expires_at=NULL;
                    UPDATE control_locks SET client_id='channel';
                """)
        self.assertTrue(storage.release_lock("device", "alice", client_id="channel"))
        self.assertIsNone(storage.active_control_owner("device"))

    async def test_admin_auto_request_does_not_take_control(self):
        socket = AsyncMock()
        admin = {"role": "admin", "username": "bob"}
        with patch.object(mirror_websocket.manager, "broadcast", AsyncMock()):
            for owner, connection in (("alice", "other"), ("bob", "another-tab"), ("bob", "http")):
                storage.acquire_lock("device", owner, connection, force=True)
                before = storage.get_lock("device")
                await mirror_websocket.handle_control_text(
                    socket, admin, "device", "new-tab",
                    json.dumps({"type": "acquire_control", "force": False, "only_if_free": True}),
                )
                reply = socket.send_json.await_args.args[0]
                self.assertFalse(reply["ok"])
                self.assertEqual(reply["owner"], owner)
                self.assertEqual(storage.get_lock("device"), before)
            await mirror_websocket.handle_control_text(
                socket, admin, "device", "new-tab", '{"type":"takeover_control"}',
            )
            self.assertTrue(storage.lock_owned_by("device", "bob", "new-tab"))

    async def test_simultaneous_viewers_leave_one_owner(self):
        async def claim(user):
            return await asyncio.to_thread(storage.acquire_lock, "device", user, user, only_if_free=True)

        replies = await asyncio.gather(claim("alice"), claim("bob"))
        self.assertEqual(sum(reply["ok"] for reply in replies), 1)
        self.assertEqual(replies[0]["owner"], replies[1]["owner"])
