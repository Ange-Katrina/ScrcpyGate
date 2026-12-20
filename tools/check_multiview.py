"""Shared-stream joins, backpressure, and departures without Android hardware."""
import asyncio
import struct
import time
import unittest
from unittest.mock import AsyncMock, Mock, patch

from scrcpy import SCRCPY_SERVER_VERSION
from app import mirror_websocket as ws
from app.mirror_manager import MirrorManager
from app.mirror_runtime import ClientSession, MirrorSession, _raw_v2_sequence, unpack_raw_v2_packet


class MultiViewerChecks(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.manager = MirrorManager()
        with patch.object(ws.storage, "get_settings", return_value={}):
            self.session = MirrorSession("d", "test", asyncio.get_running_loop())
        self.manager.sessions["d"] = self.session
        self.session._reset_video_state("raw")
        self.session.running = True
        self.session.snapshot = Mock(return_value={})
        self.session.schedule_video_reset = Mock()
        self.session._stop_locked = AsyncMock(return_value=True)
        self.first = self.join("first")
        self.session.schedule_video_reset.reset_mock()

    def join(self, name):
        client = ClientSession(name, name, AsyncMock())
        self.assertTrue(self.session.attach_client(client, self.session.reserve_viewer(name)))
        return client

    def publish(self, key=False):
        self.session.publish_access_unit(b"idr" if key else b"delta", keyframe=key, contains_config=key)

    async def sequences(self, client):
        return [_raw_v2_sequence(await client.get_frame()) for _ in range(client.queue.qsize())]

    def _lease(self, viewer):
        viewer.linked_control_id = "control-" + viewer.id
        lock = {"device_id": "d", "username": viewer.username, "client_id": viewer.linked_control_id}

        def owned_by(device_id, username, client_id):
            return bool(lock and (device_id, username, client_id) == (
                lock["device_id"], lock["username"], lock["client_id"],
            ))

        def release(device_id, username, *, force=False, client_id=None):
            if not lock or force or owned_by(device_id, username, client_id):
                lock.clear()
                return True
            return False

        self.enterContext(patch.object(ws.storage, "get_lock", side_effect=lambda _: dict(lock) or None))
        self.enterContext(patch.object(ws.storage, "lock_owned_by", side_effect=owned_by))
        self.enterContext(patch.object(ws.storage, "release_lock", side_effect=release))
        return lock

    async def test_admin_disconnect_spectator_preserves_other_viewer_control(self):
        spectator = self.join("spectator")
        spectator.linked_control_id = "control-spectator"
        same_user_other_viewer = ClientSession("other-video", self.first.username, AsyncMock())
        same_user_other_viewer.linked_control_id = "other-control"
        self.assertTrue(self.session.attach_client(
            same_user_other_viewer, self.session.reserve_viewer(self.first.username),
        ))
        lock = self._lease(self.first)
        for viewer in (spectator, same_user_other_viewer):
            disconnected = await self.manager.disconnect_client("d", viewer.id)
            self.assertEqual(disconnected["client_id"], viewer.id)
            self.assertEqual(lock.get("client_id"), self.first.linked_control_id)
            self.assertTrue(self.session.running)

        disconnected = await self.manager.disconnect_client("d", self.first.id)
        self.assertEqual(disconnected["username"], self.first.username)
        self.assertFalse(lock)

    async def test_stop_self_releases_linked_control(self):
        lock = self._lease(self.first)
        departed = await self.manager.disconnect_client_for_user("d", self.first.id, self.first.username)
        self.assertEqual(departed["client_id"], self.first.id)
        self.assertFalse(lock)

    async def test_admin_snapshot_attributes_control_to_linked_viewer(self):
        second = ClientSession("second-video", self.first.username, AsyncMock())
        second.linked_control_id = "second-control"
        self.assertTrue(self.session.attach_client(second, self.session.reserve_viewer(self.first.username)))
        lock = self._lease(self.first)
        rows = {row["client_id"]: row["has_control"] for row in await self.manager.admin_client_snapshot()}
        self.assertEqual(rows, {self.first.id: True, second.id: False})
        lock["client_id"] = self.first.id  # legacy lease keyed directly to the video viewer
        rows = {row["client_id"]: row["has_control"] for row in await self.manager.admin_client_snapshot()}
        self.assertEqual(rows, {self.first.id: True, second.id: False})

    async def test_readdress_waits_to_reuse_device_until_old_transport_stops(self):
        stopping, finish = asyncio.Event(), asyncio.Event()

        async def stop_old_transport():
            stopping.set()
            await finish.wait()
            self.session.running = False
            return True

        other = Mock(available=True)
        self.manager.sessions["other"] = other
        with patch.object(self.session, "stop", side_effect=stop_old_transport), \
                patch.object(ws.storage, "get_device", return_value={"address": "new-target", "enabled": True}):
            updating = asyncio.create_task(self.manager.reconfigure_device("d", "new-target"))
            reconnecting = None
            try:
                await asyncio.wait_for(stopping.wait(), timeout=2)
                reconnecting = asyncio.create_task(self.manager.get_or_create("d"))
                self.assertIs(await asyncio.wait_for(self.manager.get_or_create("other"), timeout=2), other)
                self.assertFalse(reconnecting.done())
                self.assertIs(self.manager.sessions["d"], self.session)
            finally:
                finish.set()
                self.assertTrue(await asyncio.wait_for(updating, timeout=2))
                if reconnecting is not None:
                    active = await asyncio.wait_for(reconnecting, timeout=2)
                    self.assertIs(active, self.session)
                    self.assertEqual(active.address, "new-target")
            self.assertFalse(self.manager._reconfiguring_devices)

    async def test_static_screen_click_publishes_without_another_picture(self):
        def packet(data, flags=0):
            return struct.pack(">QI", flags, len(data)) + data

        config = b"\x00\x00\x01\x67\x42\x00\x1f\x00\x00\x01\x68\xce"
        key = b"\x00\x00\x01\x65\x88\x84"
        delta = b"\x00\x00\x01\x41\x9a\x20"
        config_bit = 62 if SCRCPY_SERVER_VERSION == "5.1" else 63
        stream = packet(config, 1 << config_bit) + packet(key, 1 << (config_bit - 1))
        for byte in stream:
            self.session.publish_video(bytes([byte]))
        await asyncio.sleep(0)
        self.assertEqual(self.first.queue.qsize(), 1)
        frame = unpack_raw_v2_packet(await self.first.get_frame())
        self.assertTrue(frame.keyframe and frame.contains_config)
        self.assertEqual(frame.payload, config + key)
        click = packet(delta, 1000000)
        self.session.publish_video(click[:-1])
        await asyncio.sleep(0)
        self.assertTrue(self.first.queue.empty())
        self.session.publish_video(click[-1:])
        await asyncio.sleep(0)
        self.assertEqual(self.first.queue.qsize(), 1)
        self.assertEqual(unpack_raw_v2_packet(await self.first.get_frame()).payload, delta)
        self.session.publish_video(click + click)
        await asyncio.sleep(0)
        self.assertEqual(await self.sequences(self.first), [3, 4])

    async def test_single_view_promotes_only_grid_stream(self):
        target = dict(self.session.video_options, profile="custom", max_fps=30)
        self.session.video_options = dict(target, profile="grid", max_fps=1)
        token = self.session.reserve_viewer("single")
        with patch("app.mirror_runtime.adb_monitor.ensure_connected", return_value={"ok": True}), \
                patch("app.mirror_runtime.storage.get_setting", side_effect=lambda k, default="": default), \
                patch("app.mirror_runtime.storage.get_settings", return_value={"video_bandwidth_preset": "2mbps"}), \
                patch.object(self.session, "_start_scrcpy", return_value=True) as start, \
                patch.object(self.session, "_wait_for_stream_health", return_value=True):
            self.assertTrue(await self.session.start(target, reservation_token=token))
            start.assert_not_called()
            self.first.grid_view = True
            pending = self.session.reserve_viewer("other")
            self.assertTrue(await self.session.start(target, reservation_token=token))
            start.assert_not_called()
            self.session.release_viewer_reservation(pending, "other")
            self.assertTrue(await self.session.start(target, reservation_token=token))
            start.assert_called_once()
            self.assertLessEqual(start.call_args.args[0], 1_300_000)
            self.assertEqual(self.session.video_options["max_fps"], 30)
            self.assertEqual((await self.first.get_frame()).video["max_fps"], 30)

    async def test_late_join(self):
        for mode in ("raw", "protocol"):
            self.session.effective_stream_mode = mode
            self.publish(True)
            self.publish()
            self.publish()
            second = self.join("late")
            self.publish()
            current = await self.sequences(self.first)
            self.assertEqual(len(current), 4)
            self.assertEqual(await self.sequences(second), current)
            self.session.remove_client(second.id)
            self.session.schedule_video_reset.assert_not_called()

    async def test_short_gop_join_preserves_live_encoder_and_recovery(self):
        self.session.encoder = {"short_gop": True}
        gen = self.session._current_video_generation()
        self.session.prime_client(self.first, reason="client_join")
        self.session.schedule_video_reset.assert_not_called()
        self.session._check_keyframe_progress(self.first.id, gen - 1)
        self.session.schedule_video_reset.assert_not_called()
        self.session._check_keyframe_progress(self.first.id, gen)
        self.session.schedule_video_reset.assert_called_once_with("client_join")
        self.session.schedule_video_reset.reset_mock()
        self.publish(True)
        self.session._check_keyframe_progress(self.first.id, gen)
        self.session.prime_client(self.first, reason="client_join")
        self.session.schedule_video_reset.assert_not_called()
        self.assertEqual(await self.sequences(self.first), [1])
        self.session.prime_client(self.first, reason="player_reset")
        self.session.schedule_video_reset.assert_called_once_with("player_reset")
        self.session.schedule_video_reset.reset_mock()
        self.session._last_published_frame_at = 0
        self.session.prime_client(self.first, reason="client_join")
        self.session.schedule_video_reset.assert_called_once_with("client_join")

    async def test_late_fallback_cannot_reset_shared_or_departed_client(self):
        self.session.encoder = {"short_gop": True}
        gen = self.session._current_video_generation()
        self.join("second")
        self.session._check_keyframe_progress(self.first.id, gen)
        self.session.remove_client(self.first.id)
        self.session._check_keyframe_progress(self.first.id, gen)
        self.session.schedule_video_reset.assert_not_called()

    async def test_incomplete_chain(self):
        self.publish(True)
        for _ in range(17):
            await self.sequences(self.first)
            self.publish()
        second = self.join("late")
        self.publish()
        self.assertEqual(await self.sequences(second), [1])
        self.assertTrue(second.needs_keyframe)
        self.publish(True)
        self.publish()
        self.assertEqual(await self.sequences(second), [20, 21])
        self.session.schedule_video_reset.assert_not_called()

    async def test_slow_socket_isolated(self):
        slow = self.join("slow")
        slow.queue_limit = 2
        self.publish(True)
        self.publish()
        self.publish()
        self.publish()
        self.assertTrue(slow.needs_keyframe)
        self.assertEqual(await self.sequences(self.first), [1, 2, 3, 4])
        self.assertEqual(self.first.drops, 0)
        self.publish(True)
        self.assertFalse(slow.needs_keyframe)
        self.session.schedule_video_reset.assert_not_called()

    async def test_burst_recovery_does_not_restart_short_gop_encoder(self):
        self.session.encoder = {"short_gop": True}
        self.first.queue_limit = 2
        self.publish(True)
        await self.sequences(self.first)
        with patch.object(self.session.loop, "call_later") as timer:
            for _ in range(3):
                self.publish()
        self.assertTrue(self.first.needs_keyframe)
        self.session.schedule_video_reset.assert_not_called()
        timer.assert_called_once()
        delay, callback, *args = timer.call_args.args
        self.assertLessEqual(delay, 0.2)
        self.publish(True)
        self.publish()
        self.assertEqual(await self.sequences(self.first), [5, 6])
        callback(*args)
        self.session.schedule_video_reset.assert_not_called()

    async def test_stalled_burst_requests_reset_only_for_current_viewer(self):
        self.session.encoder = {"short_gop": True}
        self.first.queue_limit = 2
        with patch.object(self.session.loop, "call_later") as timer:
            self.publish(True)
            self.publish()
            self.publish()
        timer.assert_called_once()
        _, callback, *args = timer.call_args.args
        callback(*args)
        self.session.schedule_video_reset.assert_called_once_with("queue_overflow")
        self.session.schedule_video_reset.reset_mock()
        self.join("second")
        callback(*args)
        self.session.remove_client(self.first.id)
        callback(*args)
        self.session.schedule_video_reset.assert_not_called()

    async def test_skip_stale_overflow_after_cooldown_but_allow_manual_reset(self):
        self.session.scrcpy = Mock()
        self.session._last_video_reset_at = time.monotonic()
        self.first.needs_keyframe = True
        with patch("app.mirror_runtime.asyncio.sleep", new=AsyncMock(side_effect=lambda _: self.publish(True))) as wait:
            self.assertFalse(await self.session.request_video_reset("queue_overflow"))
            wait.assert_awaited_once()
        self.session.scrcpy.scrcpy_send_control.assert_not_called()
        self.session._last_video_reset_at = 0
        self.session.scrcpy.scrcpy_send_control.return_value = True
        self.assertTrue(await self.session.request_video_reset("player_reset"))
        self.session.scrcpy.scrcpy_send_control.assert_called_once()

    async def test_regular_gop_keeps_immediate_reset(self):
        self.first.queue_limit = 2
        self.publish(True)
        self.publish()
        self.publish()
        self.session.schedule_video_reset.assert_called_once_with("queue_overflow")

    async def test_no_old_frames_after_restart(self):
        self.publish(True)
        self.publish()
        self.session._reset_video_state("raw")
        second = self.join("late")
        self.assertTrue(second.queue.empty())
        self.publish(True)
        self.assertEqual(await self.sequences(second), [1])

    async def leave(self):
        return await self.manager.stop_if_no_clients(
            "d", wait_seconds=2, departing_client_id="first", departing_username="first"
        )

    async def test_leave_with_other_viewer_or_pending_join(self):
        other = self.join("other")
        self.assertFalse(await asyncio.wait_for(self.leave(), 0.5))
        self.session.remove_client(other.id)
        token = self.session.reserve_viewer("pending")
        self.assertFalse(await asyncio.wait_for(self.leave(), 0.5))
        self.session.remove_client(self.first.id)
        self.assertFalse(await self.leave())
        self.session.release_viewer_reservation(token, "pending")
        self.assertTrue(await self.leave())
        self.session._stop_locked.assert_awaited_once()

    async def test_join_during_leave(self):
        leaving = asyncio.create_task(self.leave())
        await asyncio.sleep(0)
        self.assertFalse(leaving.done())
        async with asyncio.timeout(0.5):
            async with self.manager.target_guard(self.session):
                self.join("other")
                self.session.remove_client(self.first.id)
            self.assertFalse(await leaving)
        self.session._stop_locked.assert_not_awaited()

    async def test_cancelled_handshake(self):
        socket = AsyncMock()
        socket.query_params = {}
        with (
            patch.object(ws, "manager", self.manager),
            patch.object(ws.storage, "user_can", return_value=True),
            patch.object(ws.storage, "start_viewer_watch", side_effect=asyncio.CancelledError),
            patch.object(ws, "record_registry", Mock()),
        ):
            with self.assertRaises(asyncio.CancelledError):
                await ws.video_socket(socket, {"username": "late"}, "d")
        self.assertEqual(list(self.session.clients), ["first"])
        self.assertNotIn("late", ws._video_connection_counts)
        self.assertFalse(self.manager._disconnect_stop_tasks)

    async def test_join_reuses_stream_without_extra_broadcast(self):
        token = self.session.reserve_viewer("late")
        self.manager.broadcast = AsyncMock()
        with patch.object(self.session, "_stop_locked", AsyncMock()) as stop:
            self.assertTrue(await self.manager.start("d", self.session.video_options, reservation_token=token))
            stop.assert_not_awaited()
        self.manager.broadcast.assert_not_awaited()
        self.assertTrue(self.session.attach_client(ClientSession("late", "late", AsyncMock()), token))
        self.assertEqual(len(self.session.clients), 2)
