"""Exercise RTC -> raw-v2 signaling against a real session and bounded frame queue."""
import asyncio
import time
import unittest
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock, patch

from app.mirror_manager import MirrorManager
from app.mirror_runtime import ClientSession, MirrorSession, SCRCPY_RESET_VIDEO_MESSAGE, _raw_v2_sequence
from app.mirror_websocket import _VideoStreamState
from app.rtc_bridge import RTCBridge


class RawFallbackChecks(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        with patch("app.mirror_runtime.storage.get_settings", return_value={}):
            self.session = MirrorSession("test", "synthetic", asyncio.get_running_loop())
        self.session._reset_video_state("raw")
        self.bridge = RTCBridge([], None, None)
        self.bridge.answer = AsyncMock(return_value="answer")
        self.bridge.detach = AsyncMock()
        self.send_control = Mock(return_value=True)
        self.session.scrcpy = SimpleNamespace(rtc=self.bridge, scrcpy_send_control=self.send_control)
        self.session.running = True
        self.client = ClientSession("primary", "primary", AsyncMock(), rtc_requested=True)
        self.session.add_client(self.client)
        self._state = _VideoStreamState()
        self.hello = {}
        self.assertTrue(self._state.bind_rtc(self.client, self.session, self.hello))
        await self.signal("rtc_offer", sdp="offer")
        await self._state.negotiation
        await self.client.get_frame()
        await self.signal("rtc_playing")
        self.assertTrue(self.client.rtc_active)
        self.addAsyncCleanup(self._drain_reset)

    async def test_gateway_hint_rejects_stale_capture_and_prior_bridge(self):
        s = self.session
        generation = s._current_video_generation()
        with patch.object(s, "request_sync_frame") as sync:
            s._gateway_sync(generation - 1, self.bridge)
            s._gateway_sync(generation, object())
            sync.assert_not_called()
            s._gateway_sync(generation, self.bridge)
            sync.assert_called_once_with()

    async def test_failed_ice_restart_restores_raw_once(self):
        self.bridge.answer.side_effect = TimeoutError()
        with patch.object(self.session, "prime_client") as prime:
            await self.signal("rtc_offer", sdp="replacement", restart=True)
            await self._state.negotiation
            await self.signal("rtc_fallback")
            prime.assert_called_once_with(self.client, reason="rtc_fallback")
        self.assertFalse(self.client.rtc_active)
        self.bridge.detach.assert_awaited_once_with(self.client.id)

    async def _drain_reset(self):
        reset = self.session._video_reset_task
        if reset is not None and not reset.done():
            reset.cancel()
            await asyncio.gather(reset, return_exceptions=True)

    async def signal(self, kind, **fields):
        await self._state.signal(
            {"type": kind, "rtc_epoch": self.hello["rtc_epoch"], **fields},
            self.client, self.session,
        )

    def publish(self, key=False, size=30, now=None):
        # Synthetic H.264 access units. Frame sequence and cache are real.
        flags = dict(keyframe=key, contains_config=key)
        if now is None:
            self.session.publish_access_unit(b"p" * size, **flags)
        else:
            with patch("app.mirror_runtime.time", wraps=time) as clock:
                clock.monotonic.return_value = now
                self.session.publish_access_unit(b"p" * size, **flags)

    def expire_tail(self):
        self.publish(key=True)
        for _ in range(17):
            self.publish()
        self.assertIsNone(self.session._raw_tail)

    async def sequences(self, client=None):
        viewer = client or self.client
        return [_raw_v2_sequence(await viewer.get_frame()) for _ in range(viewer.queue.qsize())]

    async def wait_reset(self):
        reset = self.session._video_reset_task
        self.assertIsNotNone(reset, "no bounded keyframe request for the sole stalled fallback viewer")
        await asyncio.wait_for(asyncio.shield(reset), 2)

    async def test_upstream_diagnostic_does_not_evict_primed_frames(self):
        self.session.scrcpy = SimpleNamespace(rtc=None, rtc_fallback_reason="upstream_ice_timeout")
        self.client.rtc_active = False
        self.client.queue = asyncio.Queue(maxsize=1)
        with patch.object(self.session, "prime_client") as prime:
            prime.side_effect = lambda client, **kw: client.push_access_unit(b"idr", keyframe=True)
            self.session._reprime_clients_after_restart(True)
        self.assertEqual(self.client.queue_bytes, 3)
        self.assertFalse(self.client.needs_keyframe)
        self.assertEqual(self.client.queue.get_nowait(), b"idr")

    async def test_shared_refresh_coalesces_and_expires_on_key_or_generation(self):
        s = self.session
        self.assertFalse(s.request_sync_frame())
        s.scrcpy.supports_sync_frame = True
        self.assertFalse(s.request_sync_frame(stalled=True))
        tick = time.monotonic()
        self.publish(key=True, now=tick)
        self.assertTrue(s.request_sync_frame(stalled=True))
        self.assertTrue(s.request_sync_frame())
        await asyncio.wait_for(s._sync_task, 1)
        self.send_control.assert_called_once_with(bytes([126]))
        self.send_control.reset_mock()
        s._next_sync = time.monotonic() + 0.02
        s.request_sync_frame()
        self.publish(key=True, now=tick)
        await asyncio.wait_for(s._sync_task, 1)
        s.request_sync_frame()
        task = s._sync_task
        s._advance_video_generation()
        await asyncio.gather(task, return_exceptions=True)
        self.assertTrue(task.cancelled())
        self.send_control.assert_not_called()

    async def test_sync_instead_of_restart_when_fallback_has_no_complete_chain(self):
        self.session.scrcpy.supports_sync_frame = True
        self.expire_tail()
        await self.signal("rtc_fallback")
        await asyncio.wait_for(self.session._sync_task, 1)
        self.send_control.assert_called_once_with(bytes([126]))
        self.assertIsNone(self.session._video_reset_task)
        self.publish()
        self.assertEqual(await self.sequences(), [])
        self.publish(key=True)
        self.assertEqual(await self.sequences(), [20])

    async def test_count_eviction_does_not_replay_stale_idr(self):
        self.expire_tail()
        await self.signal("rtc_fallback")
        self.assertEqual(await self.sequences(), [])
        self.assertTrue(self.client.needs_keyframe)
        self.publish()
        self.assertEqual(await self.sequences(), [])
        self.publish(key=True)
        self.publish()
        self.assertEqual(await self.sequences(), [20, 21])
        await self.wait_reset()
        self.send_control.assert_not_called()

    async def test_requests_once_and_bootstraps_after_reset(self):
        self.expire_tail()
        await self.signal("rtc_fallback")
        await self.signal("rtc_fallback")
        self.session.prime_client(self.client, reason="player_reset")
        await self.wait_reset()
        self.send_control.assert_called_once_with(SCRCPY_RESET_VIDEO_MESSAGE)
        self.publish()
        self.assertEqual(await self.sequences(), [])
        self.publish(key=True)
        self.publish()
        self.assertEqual(await self.sequences(), [20, 21])
        self.assertFalse(self.client.needs_keyframe)

    async def test_byte_eviction_does_not_replay_stale_idr(self):
        self.publish(key=True)
        for _ in range(3):
            self.publish(size=725_000)
        self.assertIsNone(self.session._raw_tail)
        await self.signal("rtc_fallback")
        self.assertEqual(await self.sequences(), [])
        await self.wait_reset()
        self.send_control.assert_called_once_with(SCRCPY_RESET_VIDEO_MESSAGE)

    async def test_old_idr_with_slow_but_recently_advancing_tail_is_not_live(self):
        now = time.monotonic()
        self.publish(key=True, now=now - 5)
        self.publish(now=now)
        self.assertIsNotNone(self.session._raw_tail)
        await self.signal("rtc_fallback")
        self.assertEqual(await self.sequences(), [])
        await self.wait_reset()
        self.send_control.assert_called_once_with(SCRCPY_RESET_VIDEO_MESSAGE)

    async def test_old_but_current_static_chain_replays_without_restart(self):
        old = time.monotonic() - 120
        self.publish(key=True, now=old)
        self.publish(now=old + .1)
        await self.signal("rtc_fallback")
        self.assertEqual(await self.sequences(), [1, 2])
        self.assertFalse(self.client.needs_keyframe)
        self.assertIsNone(self.session._video_reset_task)
        self.send_control.assert_not_called()

    async def test_recent_chain_replays_then_follows_contiguous_live_frames(self):
        self.publish(key=True)
        for _ in range(4):
            self.publish()
        await self.signal("rtc_fallback")
        self.publish()
        self.assertEqual(await self.sequences(), [1, 2, 3, 4, 5, 6])
        self.assertIsNone(self.session._video_reset_task)
        self.send_control.assert_not_called()

    async def test_new_viewer_receives_raw_while_master_is_off_and_first_peer_stays_on_rtc(self):
        other = ClientSession("late", "late", AsyncMock(), rtc_requested=True)
        self.session.add_client(other)
        with patch("app.runtime_settings._live", {"SG_RTC_ENABLED": False}):
            hello = {}
            self.assertFalse(_VideoStreamState().bind_rtc(other, self.session, hello))
            self.assertNotIn("rtc", hello)
            self.publish(key=True)
            self.publish()
            self.assertEqual(await self.sequences(other), [1, 2])
            self.assertEqual(await self.sequences(), [])
            self.assertTrue(self.client.rtc_active)
            self.bridge.detach.assert_not_called()
            self.send_control.assert_not_called()

    async def test_queue_cannot_fit_whole_gop_keeps_notices_but_no_preview(self):
        self.client.queue_limit = 4
        self.client.push_notice({"type": "note"})
        self.publish(key=True)
        self.publish()
        self.publish()
        await self.signal("rtc_fallback")
        self.assertEqual((await self.client.get_frame()).payload["type"], "note")
        self.assertEqual(await self.sequences(), [])
        await self.wait_reset()
        self.send_control.assert_called_once_with(SCRCPY_RESET_VIDEO_MESSAGE)

    async def test_overflow_after_fallback_does_not_replay_preview(self):
        self.client.queue_limit = 4
        self.publish(key=True)
        self.publish()
        await self.signal("rtc_fallback")
        for _ in range(3):
            self.publish()
        self.assertTrue(self.client.needs_keyframe)
        self.assertEqual(await self.sequences(), [])
        await self.wait_reset()
        self.send_control.assert_called_once_with(SCRCPY_RESET_VIDEO_MESSAGE)

    async def test_shared_waits_natural_idr_and_retry_cannot_replay_stale_preview(self):
        other = ClientSession("other", "other", AsyncMock())
        self.session.add_client(other)
        self.publish(key=True)
        for sequence in range(1, 19):
            if sequence > 1:
                self.publish()
            self.assertEqual(await self.sequences(other), [sequence])
        self.assertIsNone(self.session._raw_tail)
        await self.signal("rtc_fallback")
        self.session.prime_client(self.client, reason="player_reset")
        self.session.prime_client(self.client, reason="control_player_reset")
        self.publish()
        self.assertEqual(await self.sequences(), [])
        self.publish(key=True)
        self.publish()
        self.assertEqual(await self.sequences(), [20, 21])
        self.assertEqual(await self.sequences(other), [19, 20, 21])
        self.assertIsNone(self.session._video_reset_task)
        self.send_control.assert_not_called()

    async def test_shared_fallback_requests_once_when_other_viewer_leaves_without_new_frames(self):
        other = ClientSession("spectator", "spectator", AsyncMock())
        self.session.add_client(other)
        self.publish(key=True)
        for sequence in range(1, 19):
            if sequence > 1:
                self.publish()
            self.assertEqual(await self.sequences(other), [sequence])
        await self.signal("rtc_fallback")
        self.assertIsNone(self.session._video_reset_task)
        self.assertTrue(self.client.needs_keyframe)
        self.publish()
        self.assertEqual(await self.sequences(other), [19], "the healthy spectator is not interrupted")
        self.send_control.assert_not_called()
        self.session.remove_client(other.id)
        await asyncio.sleep(0)
        await self.wait_reset()
        self.send_control.assert_called_once_with(SCRCPY_RESET_VIDEO_MESSAGE)
        self.assertEqual(await self.sequences(), [])
        # A subsequent departure/reservation churn cannot request the old refresh again.
        self.session.remove_client(other.id)
        new_token = self.session.reserve_viewer("reconnect")
        self.assertTrue(self.session.release_viewer_reservation(new_token, "reconnect"))
        await asyncio.sleep(0)
        self.assertIsNone(self.session._video_reset_task)
        self.publish(key=True)
        self.publish()
        self.assertEqual(await self.sequences(), [20, 21])

    async def test_explicit_release_of_last_reservation_unblocks_fallback(self):
        self.expire_tail()
        first = self.session.reserve_viewer("one")
        second = self.session.reserve_viewer("two")
        await self.signal("rtc_fallback")
        self.assertIsNone(self.session._video_reset_task)
        self.assertFalse(self.session.release_viewer_reservation(first, "wrong-owner"))
        self.assertTrue(self.session.release_viewer_reservation(first, "one"))
        await asyncio.sleep(0)
        self.assertIsNone(self.session._video_reset_task)
        self.assertTrue(self.session.release_viewer_reservation(second, "two"))
        await asyncio.sleep(0)
        await self.wait_reset()
        self.send_control.assert_called_once_with(SCRCPY_RESET_VIDEO_MESSAGE)

    async def test_manager_expiry_of_last_reservation_unblocks_static_fallback(self):
        self.expire_tail()
        manager = MirrorManager()
        manager.sessions[self.session.device_id] = self.session
        token = self.session.reserve_viewer("pending", ttl_seconds=.10)
        expiry = manager.schedule_reservation_expiry(self.session.device_id, self.session, token, "pending", .11)
        await self.signal("rtc_fallback")
        self.assertIsNone(self.session._video_reset_task)
        self.assertFalse(await asyncio.wait_for(expiry, 2))  # one viewer still owns the stream
        await self.wait_reset()
        self.send_control.assert_called_once_with(SCRCPY_RESET_VIDEO_MESSAGE)

    async def test_departure_does_not_reset_after_a_natural_complete_gop(self):
        self.expire_tail()
        other = ClientSession("other", "other", AsyncMock())
        self.session.add_client(other)
        await self.signal("rtc_fallback")
        self.publish(key=True)
        self.assertEqual(await self.sequences(), [19])
        self.session.remove_client(other.id)
        await asyncio.sleep(0)
        self.assertIsNone(self.session._video_reset_task)
        self.send_control.assert_not_called()

    async def test_new_reservation_rechecked_after_departure(self):
        self.expire_tail()
        other = ClientSession("other", "other", AsyncMock())
        self.session.add_client(other)
        await self.signal("rtc_fallback")
        self.session.remove_client(other.id)
        token = self.session.reserve_viewer("reconnect")
        await asyncio.sleep(0)
        self.assertIsNone(self.session._video_reset_task)
        self.send_control.assert_not_called()
        self.session.release_viewer_reservation(token, "reconnect")
        await asyncio.sleep(0)
        await self.wait_reset()
        self.send_control.assert_called_once_with(SCRCPY_RESET_VIDEO_MESSAGE)

    async def test_other_departure_does_not_transfer_ticket_to_new_generation(self):
        self.expire_tail()
        other = ClientSession("other", "other", AsyncMock())
        self.session.add_client(other)
        await self.signal("rtc_fallback")
        self.session.remove_client(other.id)
        self.session._advance_video_generation()
        await asyncio.sleep(0)
        self.assertIsNone(self.session._video_reset_task)
        self.send_control.assert_not_called()

    async def test_scheduled_refresh_does_not_transfer_to_replacement_source(self):
        self.expire_tail()
        other = ClientSession("other", "other", AsyncMock())
        self.session.add_client(other)
        await self.signal("rtc_fallback")
        self.session.remove_client(other.id)
        await asyncio.sleep(0)  # recheck schedules the task; the task has yet to enter
        reset = self.session._video_reset_task
        self.assertIsNotNone(reset)
        self.assertFalse(reset.done())
        replacement = Mock(return_value=True)
        self.session.scrcpy = SimpleNamespace(rtc=None, scrcpy_send_control=replacement)
        self.assertFalse(await asyncio.wait_for(reset, 2))
        self.send_control.assert_not_called()
        replacement.assert_not_called()

    async def test_new_loss_after_a_complete_idr_needs_its_own_refresh(self):
        self.expire_tail()
        other = ClientSession("other", "other", AsyncMock())
        self.session.add_client(other)
        await self.signal("rtc_fallback")
        self.session.remove_client(other.id)
        await asyncio.sleep(0)
        first = self.session._video_reset_task
        self.assertIsNotNone(first)
        self.client.queue_limit = 4
        self.publish(key=True)
        self.assertFalse(self.client.needs_keyframe)
        for _ in range(4):
            self.publish()
        self.assertTrue(self.client.needs_keyframe)  # a new discontinuity after useful video
        self.assertFalse(await asyncio.wait_for(first, 2), "old refresh must not handle a new gap")
        self.send_control.assert_not_called()
        await self.wait_reset()
        self.send_control.assert_called_once_with(SCRCPY_RESET_VIDEO_MESSAGE)

    async def test_leave_before_rejected_worker_finishes_keeps_one_pending_refresh(self):
        self.expire_tail()
        await self.signal("rtc_fallback")
        attempts = 0

        async def handoff(action, *args):
            nonlocal attempts
            attempts += 1
            if attempts != 1:
                return action(*args)
            token = self.session.reserve_viewer("racing-join")
            self.assertFalse(action(*args))  # final wire guard still sees another reservation
            self.assertTrue(self.session.release_viewer_reservation(token, "racing-join"))
            await asyncio.sleep(0)  # topology callback runs before this task finishes
            return False

        with patch("app.mirror_runtime.asyncio.to_thread", new=handoff):
            first = self.session._video_reset_task
            self.assertFalse(await asyncio.wait_for(first, 2))
            await asyncio.sleep(0)
            await self.wait_reset()
        self.assertEqual(attempts, 2)
        self.send_control.assert_called_once_with(SCRCPY_RESET_VIDEO_MESSAGE)

    async def test_reservation_during_cooldown_prevents_shared_reset(self):
        self.expire_tail()
        self.session._last_video_reset_at = time.monotonic()
        await self.signal("rtc_fallback")
        await asyncio.sleep(.01)
        self.session.reserve_viewer("pending")
        await self.wait_reset()
        self.send_control.assert_not_called()

    async def test_new_sole_viewer_does_not_inherit_departed_fallback_request(self):
        self.expire_tail()
        await self.signal("rtc_fallback")
        await asyncio.sleep(.01)
        self.session.remove_client(self.client.id)
        other = ClientSession(self.client.id, "replacement", AsyncMock())
        self.session.add_client(other)
        self.assertTrue(other.needs_keyframe)
        await self.wait_reset()
        self.send_control.assert_not_called()

    async def test_cooldown_rechecks_decoder_progress(self):
        self.expire_tail()
        self.session._last_video_reset_at = time.monotonic()
        await self.signal("rtc_fallback")
        await asyncio.sleep(.25)
        self.send_control.assert_not_called()
        self.publish(key=True)
        await self.wait_reset()
        self.send_control.assert_not_called()


    async def test_old_generation_does_not_reset_replacement_capture(self):
        self.expire_tail()
        await self.signal("rtc_fallback")
        await asyncio.sleep(.01)
        self.session._advance_video_generation()
        replacement = Mock(return_value=True)
        self.session.scrcpy = SimpleNamespace(rtc=None, scrcpy_send_control=replacement)
        await self.wait_reset()
        self.send_control.assert_not_called()
        replacement.assert_not_called()

    async def test_worker_rechecks_late_pending_join_after_async_precheck(self):
        self.expire_tail()
        await self.signal("rtc_fallback")

        async def handoff(action, *args):
            self.session.reserve_viewer("pending")
            return action(*args)

        with patch("app.mirror_runtime.asyncio.to_thread", new=handoff):
            await self.wait_reset()
        self.send_control.assert_not_called()
