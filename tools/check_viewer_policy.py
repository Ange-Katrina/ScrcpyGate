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
        self.policy = dict(storage.viewer_stop_settings(storage.DEFAULT_SETTINGS), viewer_focus_enabled=False)

    def test_countdown_never_exceeds_initial_or_renewed_limit(self):
        viewer = ClientSession("a", "user", Mock())
        viewer.watch_policy = dict(self.policy, max_session_minutes=2, viewer_control_renew_enabled=True)
        # (8.002 + 120) - 8.002 is 120.00000000000001 on a binary64 clock.
        for renewed in (False, True):
            viewer.watch_since = 0.0 if renewed else 8.002
            viewer.renewed_at = 8.002 if renewed else None
            for elapsed, expected in ((0, 120), (1.3, 119), (119.9, 1)):
                with self.subTest(renewed=renewed, elapsed=elapsed), patch.object(
                    ws.time, "monotonic", return_value=8.002 + elapsed
                ):
                    self.assertEqual(ws._remaining_limit(viewer), expected)
                    self.assertEqual(ws._watch_deadline(viewer), 8.002 + 120)
        viewer.watch_policy["max_session_minutes"] = 0
        self.assertEqual(ws._remaining_limit(viewer), 0)

    def test_focus_pause_and_stable_reset(self):
        policy = storage.viewer_stop_settings(storage.DEFAULT_SETTINGS)
        self.assertTrue(policy["viewer_focus_enabled"])
        activity = ViewerActivity(last_input=0)
        self.assertIsNone(activity.expired(policy, False, 7200))
        activity.update({"blur": True}, 7200, policy)
        activity.update({"hidden": True}, 7220, policy)
        activity.update({}, 7230, policy)
        activity.update({}, 7235, policy)
        activity.update({"blur": True}, 7239, policy)
        self.assertEqual(activity.focus_deadline(policy), 7539)
        activity.update({}, 7538, policy)
        self.assertIsNone(activity.expired(policy, True, 7548))
        activity.update({"hidden": True}, 7548, policy)
        self.assertIsNone(activity.expired(policy, True, 7877))
        self.assertEqual(activity.expired(policy, True, 7878), "hidden")

    def test_focus_reconnect_and_custom_windows(self):
        updates = _viewer_stop_updates({"viewer_focus_grace_seconds": 0,
            "viewer_focus_timeout_seconds": 45, "viewer_focus_reset_seconds": 3}, storage.DEFAULT_SETTINGS)
        policy = storage.viewer_stop_settings(updates)
        activity = ViewerActivity(last_input=0)
        activity.update({"blur": True, "awayMs": 41000}, 100, policy)
        activity.update({"blur": True, "awayMs": 0}, 101, policy)
        self.assertEqual(activity.expired(policy, False, 104), "blur")
        for key, bad in (("viewer_focus_enabled", 1), ("viewer_focus_reset_seconds", 0),
                         ("viewer_focus_timeout_seconds", 0), ("viewer_focus_grace_seconds", -1)):
            with self.assertRaises(VideoOptionError):
                _viewer_stop_updates({key: bad}, storage.DEFAULT_SETTINGS)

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
    async def test_control_renews_only_bound_live_viewer(self):
        socket = AsyncMock()
        user = {"username": "user"}
        viewer = ClientSession("a", "user", socket)
        other = ClientSession("b", "user", socket)
        session = Mock(clients={"a": viewer, "b": other}, last_error="test")
        policy = dict(storage.viewer_stop_settings(storage.DEFAULT_SETTINGS), viewer_focus_enabled=False, max_session_minutes=2)
        viewer.watch_policy = other.watch_policy = policy
        viewer.watch_since = other.watch_since = time.monotonic() - 115
        lease = ws.ControlLeaseState()
        lease.mark_verified(4)
        with (patch.dict(ws.manager.sessions, {"d": session}),
              patch.object(ws.manager, "get_or_create", return_value=session),
              patch.object(ws, "control_lock_epoch", return_value=4)):
            await ws.handle_control_text(socket, user, "d", "ctrl", '{"type":"bind_viewer","id":"a"}', lease)
            touch = bytearray(32)
            touch[0] = 2
            touch[19] = touch[21] = 1
            session.send_control_for_epoch.return_value = False
            await ws.handle_control_bytes(socket, user, "d", "ctrl", bytes(touch), lease)
            self.assertIsNone(viewer.renewed_at)
            session.send_control_for_epoch.return_value = True
            await ws.handle_control_bytes(socket, user, "d", "ctrl", bytes(touch), lease)
            self.assertEqual(ws._remaining_limit(viewer), 120)
            self.assertEqual(ws._remaining_limit(other), 5)
            self.assertEqual((await asyncio.wait_for(viewer.get_frame(), 1)).payload,
                             {"type": "viewer_limit", "limit_seconds": 120})
            self.assertTrue(other.queue.empty())

    async def test_limit_rejoin_and_expiry(self):
        manager = MirrorManager()
        socket = AsyncMock()
        with patch.object(storage, "get_settings", return_value={}):
            session = MirrorSession("d", "test", asyncio.get_running_loop())
        manager.sessions["d"] = session
        session.running = True
        session.started_at = time.monotonic() - 600
        policy = dict(storage.viewer_stop_settings(storage.DEFAULT_SETTINGS), viewer_focus_enabled=False, max_session_minutes=1)
        original = ClientSession("old", "user", socket)
        session.add_client(original)
        session.remove_client("old")
        viewer = ClientSession("fresh", "user", socket, linked_control_id="ctrl")
        viewer.watch_policy = policy
        session.add_client(viewer)
        self.assertEqual(ws._remaining_limit(viewer), 60)
        self.assertEqual(await manager.stop_expired_sessions(60), [])
        viewer.watch_since -= 61
        ws._renew_control_viewer(session, ws.ControlLeaseState(viewer_id="fresh"), "user", "ctrl", time.monotonic())
        self.assertIsNone(viewer.renewed_at)
        state = ws._VideoStreamState()
        await ws._video_receiver(socket, viewer, session, "d", "user", None, state)
        socket.close.assert_awaited_once_with(code=4410, reason="session_limit")
        self.assertEqual(state.end_reason, "session_limit")

    async def test_renew_disabled_or_wrong_binding(self):
        viewer = ClientSession("a", "user", AsyncMock(), linked_control_id="ctrl")
        session = Mock(clients={"a": viewer})
        lease = ws.ControlLeaseState(viewer_id="a")
        updates = _viewer_stop_updates({"viewer_control_renew_enabled": False}, storage.DEFAULT_SETTINGS)
        viewer.watch_policy = dict(storage.viewer_stop_settings(updates), viewer_focus_enabled=False, max_session_minutes=1)
        ws._renew_control_viewer(session, lease, "user", "ctrl", time.monotonic())
        self.assertIsNone(viewer.renewed_at)
        viewer.watch_policy["viewer_control_renew_enabled"] = True
        ws._renew_control_viewer(session, lease, "user", "wrong", time.monotonic())
        ws._renew_control_viewer(session, lease, "other", "ctrl", time.monotonic())
        self.assertIsNone(viewer.renewed_at)

    async def test_real_demux_preserves_source_frame_spacing_without_retaining_frame_payloads(self):
        with patch.object(storage, 'get_settings', return_value={}):
            session = MirrorSession('d', 'test', asyncio.get_running_loop())
        session._reset_video_state('raw', '5.1')
        payload = bytes.fromhex('000000014180')
        for pts in (901000, 936000):
            packet = pts.to_bytes(8, 'big') + len(payload).to_bytes(4, 'big') + payload
            session.publish_video(packet[:6])
            session.publish_video(packet[6:])
            await asyncio.sleep(0)
        result = session.frame_cadence(time.monotonic(), 3000)
        self.assertEqual(result['gatewayFrames'], 2)
        self.assertEqual(result['sourcePtsGapMs'], 35)
        self.assertTrue(all(type(value) in (int, float) for row in session._cadence for value in row))

    async def test_gateway_gap_uses_the_same_pts_pair_and_resets(self):
        with patch.object(storage, 'get_settings', return_value={}):
            session = MirrorSession('d', 'test', asyncio.get_running_loop())
        now = time.monotonic()
        def feed(age, pts, reset=False):
            with patch('app.mirror_runtime.time.monotonic', return_value=now-age+0.003):
                session.publish_access_unit(b'video', keyframe=False, received_at=now-age, pts_us=pts, discontinuity=reset)
        feed(4, 900)
        feed(.35, 1000)
        feed(.15, 34000)
        feed(.12, 200000)
        self.assertEqual(session.frame_cadence(now, 3000), dict(gatewayFrames=3, gatewayAgeMs=120,
                         gatewayWorkMs=3, gatewayGapMs=200, gatewayGapAgeMs=150, gatewaySeq=3, sourcePtsGapMs=33))
        self.assertEqual(session.frame_cadence(now, 100), {'gatewayFrames': 0})
        feed(.1, 200, True)
        feed(.05, 100)
        result = session.frame_cadence(now, 3000)
        self.assertEqual(result['gatewayFrames'], 2)
        self.assertNotIn('sourcePtsGapMs', result)
        session._advance_video_generation()
        self.assertEqual(session.frame_cadence(now, 3000), {'gatewayFrames': 0})

    async def test_cadence_probe_never_displaces_video_or_refreshes_activity(self):
        for mode in ('rtc', 'raw', 'busy', 'grid', 'stopped', 'tiny'):
            socket = AsyncMock()
            client = ClientSession('a', 'user', socket, grid_view=mode == 'grid', rtc_active=mode == 'rtc')
            client.watch_policy = storage.viewer_stop_settings(storage.DEFAULT_SETTINGS)
            if mode == 'busy':
                client.queue.put_nowait(b'video')
            if mode == 'tiny':
                client.queue_limit = 1
            session = Mock(running=mode != 'stopped')
            session._current_video_generation.return_value = 4
            session.frame_cadence.return_value = {'gatewayFrames': 2}
            def probe(token, window):
                return json.dumps(dict(type='video_cadence', token=token, windowMs=window))
            def receive():
                yield probe(True, 3000)
                yield probe(1, 3001)
                yield probe('bad', 200)
                yield probe(2, 3000)
                if mode in ('rtc', 'raw'):
                    self.assertEqual(client.queue.get_nowait().payload, dict(type='video_cadence', token=2,
                                     epoch=4, sample={'gatewayFrames': 2}))
                yield probe(3, 500)
                yield json.dumps({'type': 'viewer_end', 'mode': 'hidden'})
            socket.receive_text.side_effect = receive()
            await ws._video_receiver(socket, client, session, 'd', 'user', None, ws._VideoStreamState())
            self.assertEqual(session.frame_cadence.call_count, int(mode in ('rtc', 'raw')))
            if mode == 'busy':
                self.assertEqual(client.queue.get_nowait(), b'video')
            self.assertIsNone(client.renewed_at)
            self.assertTrue(client.queue.empty())

    async def test_video_ping_is_bounded_and_never_displaces_frames(self):
        for busy in (False, True):
            socket = AsyncMock()
            client = ClientSession("a", "user", socket)
            client.watch_policy = storage.viewer_stop_settings(storage.DEFAULT_SETTINGS)
            if busy:
                client.queue.put_nowait(b"video")
            socket.receive_text.side_effect = [
                json.dumps({"type": "video_ping", "token": token}) for token in (True, "bad", 1, 2)
            ] + [json.dumps({"type": "viewer_end", "mode": "hidden"})]
            await ws._video_receiver(socket, client, Mock(), "d", "user", None, ws._VideoStreamState())
            frame = client.queue.get_nowait()
            if busy:
                self.assertEqual(frame, b"video")
            else:
                self.assertEqual(frame.payload, {"type": "video_pong", "token": 1})
            self.assertTrue(client.queue.empty())

    async def test_focus_supersedes_limit_and_stops_away_viewer(self):
        socket = AsyncMock()
        client = ClientSession("a", "user", socket)
        client.watch_policy = dict(storage.viewer_stop_settings(storage.DEFAULT_SETTINGS), max_session_minutes=1)
        client.watch_since -= 3600
        self.assertEqual(ws._remaining_limit(client), 0)
        socket.receive_text.return_value = json.dumps({"type": "viewer_activity", "blur": True, "blurMs": 330000})
        state = ws._VideoStreamState()
        await asyncio.wait_for(ws._video_receiver(socket, client, Mock(), "d", "user", None, state), 1)
        socket.close.assert_awaited_once_with(code=4412, reason="viewer_blur")

    async def test_server_stops_hidden_viewer(self):
        socket = AsyncMock()
        socket.receive_text.return_value = json.dumps({"type": "viewer_activity", "hidden": True, "hiddenMs": 300000})
        state = ws._VideoStreamState()
        client = ClientSession("a", "user", socket, grid_view=True)
        policy = storage.viewer_stop_settings(storage.DEFAULT_SETTINGS)
        policy["viewer_focus_enabled"] = False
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
