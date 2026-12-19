"""Shared-stream joins, backpressure, and departures without Android hardware."""
import asyncio
import struct
import unittest
from unittest.mock import AsyncMock, Mock, patch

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

    async def test_static_screen_click_publishes_without_another_picture(self):
        def packet(data, flags=0):
            return struct.pack(">QI", flags, len(data)) + data

        config = b"\x00\x00\x01\x67\x42\x00\x1f\x00\x00\x01\x68\xce"
        key = b"\x00\x00\x01\x65\x88\x84"
        delta = b"\x00\x00\x01\x41\x9a\x20"
        stream = packet(config, 1 << 63) + packet(key, 1 << 62)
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
