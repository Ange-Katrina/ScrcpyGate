"""Offline checks for viewer deadlines, control leases and shared stream cleanup."""
import asyncio
import json
import sqlite3
import time
import unittest
from unittest.mock import AsyncMock, Mock, patch

from app import mirror_websocket as ws, storage
from app.mirror_manager import MirrorManager
from app.mirror_runtime import ClientSession, MirrorSession
from app.routers.admin_video import _viewer_stop_updates
from app.video_options import VideoOptionError
from app.viewer_policy import ViewerActivity


class PolicyChecks(unittest.TestCase):
    def setUp(self):
        self.policy = storage.viewer_stop_settings(storage.DEFAULT_SETTINGS)

    def test_blur_continues_across_tab_switch(self):
        self.policy["viewer_blur_stop_enabled"] = True
        activity = ViewerActivity(last_input=0)
        activity.update({"blur": True}, 0)
        activity.update({"hidden": True}, 299)
        self.assertEqual(activity.expired(self.policy, False, 599), "hidden")
        activity.update({"blur": True}, 598)
        self.assertIsNone(activity.expired(self.policy, False, 599))
        self.assertEqual(activity.expired(self.policy, False, 600), "blur")

    def test_idle_not_reset_by_heartbeat_or_focus(self):
        activity = ViewerActivity(last_input=0)
        activity.update({"hidden": True}, 1740)
        activity.update({"blur": False}, 1799)
        self.assertEqual(activity.expired(self.policy, False, 1800), "idle")
        self.policy["viewer_grid_idle_enabled"] = False
        self.assertIsNone(activity.expired(self.policy, True, 1800))
        activity.update({"active": True}, 1801)
        self.assertIsNone(activity.expired(self.policy, False, 1802))

    def test_reconnect_cannot_move_start_forward(self):
        activity = ViewerActivity(last_input=300)
        activity.update({"hidden": True, "hiddenMs": 299000}, 300)
        activity.update({"hidden": True, "hiddenMs": 0}, 301)
        self.assertEqual(activity.expired(self.policy, True, 301), "hidden")

    def test_legacy_delays_only_migrate_once(self):
        db = sqlite3.connect(":memory:")
        self.addCleanup(db.close)
        db.execute("CREATE TABLE settings(key TEXT PRIMARY KEY, value TEXT)")
        db.execute("INSERT INTO settings VALUES ('auto_stop_minutes','17')")
        storage._migrate_viewer_delays(db)
        policy = storage.viewer_stop_settings(dict(db.execute("SELECT * FROM settings")))
        self.assertEqual((policy["unwatched_seconds"], policy["disconnect_seconds"]), (1020, 1020))
        self.assertEqual((policy["viewer_idle_minutes"], policy["control_idle_minutes"]), (0, 0))
        db.execute("UPDATE settings SET value='32' WHERE key='viewer_idle_minutes'")
        storage._migrate_viewer_delays(db)
        self.assertEqual(dict(db.execute("SELECT * FROM settings"))["viewer_idle_minutes"], "32")

    def test_validation_and_legacy_sync(self):
        for key, value in (("viewer_idle_minutes", True), ("disconnect_seconds", 0),
                           ("viewer_warning_seconds", 301), ("viewer_grid_idle_enabled", "true")):
            with self.assertRaises(VideoOptionError):
                _viewer_stop_updates({key: value}, storage.DEFAULT_SETTINGS)
        updates = _viewer_stop_updates({"viewer_stop_settings_synced": True, "viewer_hidden_stop_minutes": 8,
                                        "unwatched_seconds": 45}, storage.DEFAULT_SETTINGS)
        self.assertEqual(updates["viewer_blur_stop_minutes"], "8")
        self.assertEqual(updates["unwatched_seconds"], "45")


class ConnectionChecks(unittest.IsolatedAsyncioTestCase):
    async def test_server_stops_hidden_viewer(self):
        socket = AsyncMock()
        socket.receive_text.return_value = json.dumps({"type": "viewer_activity", "hidden": True, "hiddenMs": 300000})
        state = ws._VideoStreamState()
        client = ClientSession("a", "user", socket, grid_view=True)
        policy = storage.viewer_stop_settings(storage.DEFAULT_SETTINGS)
        with patch.object(ws, "connection_policy", return_value=policy):
            await asyncio.wait_for(ws._video_receiver(socket, client, Mock(), "device", "user", None, state), 2)
        socket.close.assert_awaited_once_with(code=4412, reason="viewer_hidden")
        self.assertEqual(state.end_reason, "viewer_hidden")

    async def test_shared_stream_and_distinct_grace(self):
        manager = MirrorManager()
        with patch.object(storage, "get_settings", return_value={}):
            session = MirrorSession("d", "test", asyncio.get_running_loop())
        manager.sessions["d"] = session
        session.running = True
        session.snapshot = Mock(return_value={})
        session._stop_locked = AsyncMock(return_value=True)
        for name in ("a", "b"):
            session.add_client(ClientSession(name, name, AsyncMock()))
        session.remove_client("a")
        self.assertFalse(await manager.schedule_disconnect_stop("d", session, 0))
        session.remove_client("b")
        token = session.reserve_viewer("b")
        self.assertFalse(await manager.schedule_disconnect_stop("d", session, 0))
        session.release_viewer_reservation(token, "b")
        session.last_client_left_at = time.monotonic() - 30
        session.disconnect_delay = 60
        self.assertFalse(await manager.stop_idle_sessions(15))
        session.last_client_left_at -= 31
        self.assertEqual(await manager.stop_idle_sessions(15), ["d"])
        session._stop_locked.assert_awaited_once()

    async def test_idle_control_release_is_connection_scoped(self):
        socket = AsyncMock()
        socket.receive.side_effect = [{"text": '{"type":"control_keepalive"}'}, {"type": "websocket.disconnect"}]
        policy = storage.viewer_stop_settings(storage.DEFAULT_SETTINGS)
        lease = ws.ControlLeaseState(last_input=time.monotonic() - 301)
        with (patch.object(ws, "ControlLeaseState", return_value=lease),
              patch.object(storage, "user_can", return_value=True),
              patch.object(storage, "get_lock", return_value=None),
              patch.object(ws, "connection_policy", return_value=policy),
              patch.object(ws, "release_control_lock", side_effect=[True, False]) as release,
              patch.object(ws.manager, "broadcast", AsyncMock()),
              patch.object(ws, "renew_control_lock") as renew):
            await ws.control_socket(socket, {"username": "user"}, "d")
        renew.assert_not_called()
        self.assertTrue(release.call_args_list[0].kwargs["only_if_owned"])
        self.assertEqual(release.call_args_list[0].kwargs["client_id"], socket.send_json.await_args_list[0].args[0]["client_id"])
        socket.send_json.assert_any_await({"type": "control_released", "ok": True, "reason": "control_idle"})
