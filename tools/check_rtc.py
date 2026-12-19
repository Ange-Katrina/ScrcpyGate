"""Offline RTC tests. No physical device, network connection, or live database."""
import asyncio
import io
import os
import threading
import unittest
from concurrent.futures import Future
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock, patch

from app.mirror_runtime import ClientSession, StreamNotice, StreamReset
from app.mirror_websocket import _VideoStreamState
from app.rtc_bridge import RTCBridge, SignalingPipe


class SignalingChecks(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.bridge = RTCBridge([], None, None)
        self.bridge.answer = AsyncMock(return_value='reply')
        self.bridge.detach = AsyncMock()
        self.client = ClientSession('one', 'user', AsyncMock(), rtc_requested=True)
        self.session = SimpleNamespace(scrcpy=SimpleNamespace(rtc=self.bridge), running=True,
                                       _current_video_generation=Mock(return_value=8), prime_client=Mock())
        self.state = _VideoStreamState()
        self.hello = {}
        self.assertTrue(self.state.bind_rtc(self.client, self.session, self.hello))
        self.assertEqual(self.hello, {'rtc': True, 'rtc_epoch': 8})

    async def send(self, kind, generation=8):
        await self.state.signal({'type': kind, 'rtc_epoch': generation, 'sdp': 'offer'}, self.client, self.session)

    async def test_keep_mse_until_playing_then_fallback_once(self):
        await self.send('rtc_playing')
        self.assertFalse(self.client.rtc_active)
        await self.send('rtc_offer')
        await self.send('rtc_offer')
        await self.state.negotiation
        self.bridge.answer.assert_awaited_once_with('one', 'offer')
        self.assertEqual((await self.client.get_frame()).payload['type'], 'rtc_answer')
        self.assertFalse(self.client.rtc_active)
        self.client.push_access_unit(b'key', keyframe=True)
        self.client.push_notice({'type': 'note'})
        await self.send('rtc_playing')
        self.assertTrue(self.client.rtc_active)
        self.assertEqual(self.client.queue_bytes, 0)
        self.assertIsInstance(await self.client.get_frame(), StreamNotice)
        await self.send('rtc_fallback')
        await self.send('rtc_fallback')
        self.assertFalse(self.client.rtc_active)
        self.session.prime_client.assert_called_once_with(self.client, reason='rtc_fallback')
        self.bridge.detach.assert_awaited_once_with('one')

    async def test_stale_signal_and_stale_ready(self):
        await self.send('rtc_offer', 7)
        self.assertIsNone(self.state.negotiation)
        await self.state.release_rtc(self.client)
        self.session._current_video_generation.return_value = 9
        self.assertFalse(self.state.bind_rtc(self.client, self.session, {'rtc_epoch': 8}))
        self.assertTrue(self.state.bind_rtc(self.client, self.session, {'rtc_epoch': 9}))
        await self.send('rtc_fallback', 8)
        self.assertIs(self.state.bridge, self.bridge)
        self.client.terminated = True
        await self.send('rtc_offer', 9)
        self.assertIsNone(self.state.negotiation)

    async def test_cancel_negotiation_on_leave(self):
        started = asyncio.Event()
        async def pending(*_):
            started.set()
            await asyncio.Event().wait()
        self.bridge.answer.side_effect = pending
        await self.send('rtc_offer')
        await asyncio.wait_for(started.wait(), 1)
        await self.state.release_rtc(self.client)
        self.assertTrue(self.client.queue.empty())
        self.bridge.detach.assert_awaited_once_with('one')

    async def test_rejected_offer_keeps_mse(self):
        self.bridge.answer.side_effect = TimeoutError()
        await self.send('rtc_offer')
        await self.state.negotiation
        self.assertFalse(self.client.rtc_active)
        self.assertEqual((await self.client.get_frame()).payload['type'], 'rtc_fallback')
        self.session.prime_client.assert_not_called()
        await self.send('rtc_fallback')
        await self.state.release_rtc(self.client)
        self.bridge.detach.assert_awaited_once_with('one')

    async def test_full_notice_queue_releases_peer_once(self):
        self.client.queue = asyncio.Queue(maxsize=1)
        self.client.push_notice({'type': 'busy'})
        await self.send('rtc_offer')
        await self.state.negotiation
        self.assertIsNone(self.state.bridge)
        self.assertEqual((await self.client.get_frame()).payload['type'], 'busy')
        await self.state.release_rtc(self.client)
        self.bridge.detach.assert_awaited_once_with('one')

    async def test_duplicate_ready_does_not_replace_negotiation(self):
        await self.send('rtc_offer')
        await self.state.negotiation
        self.assertFalse(self.state.bind_rtc(self.client, self.session, {'rtc_epoch': 8}))
        await self.send('rtc_playing')
        self.assertTrue(self.client.rtc_active)
        await self.state.release_rtc(self.client)
        self.bridge.detach.assert_awaited_once_with('one')

    async def test_incomplete_helper_answer_is_rejected(self):
        bridge = RTCBridge([], None, None)

        def send(message, waiter):
            waiter.set_result({'type': 'answer', 'peer': message['peer']})

        bridge.host = SimpleNamespace(send=send)
        with self.assertRaises(ConnectionError):
            await bridge.answer('one', 'offer')

    def test_reset_survives_frame_clear_and_is_superseded(self):
        self.client.push_stream_reset(8)
        self.client.push_access_unit(b'key', keyframe=True)
        self.client.clear_queue()
        self.assertEqual(self.client.queue.get_nowait(), StreamReset(8, None))
        self.client.push_stream_reset(9)
        self.client.push_stream_reset(10)
        self.assertEqual(self.client.queue.get_nowait(), StreamReset(10, None))
        self.assertTrue(self.client.queue.empty())

    def test_close_when_only_notices_are_queued(self):
        self.client.queue = asyncio.Queue(maxsize=1)
        self.client.push_notice({"type": "busy"})
        self.client.terminate(code=4410)
        self.assertEqual(self.client.queue.get_nowait().code, 4410)

    def test_default_and_exact_target(self):
        with patch.dict(os.environ, {'SG_RTC_TARGET': 'test', 'SG_RTC_BRIDGE': __file__,
                                     'SG_RTC_AGENT': __file__, 'SCRCPY_SERVER_VERSION': '5.1'}):
            self.assertTrue(RTCBridge.configured('test'))
            self.assertIsNotNone(RTCBridge.select('adb', 'test', '5.1', 'raw'))
            for args in [('other','5.1','raw'), ('test','3.1','raw'), ('test','5.1','legacy')]:
                self.assertIsNone(RTCBridge.select('adb', *args))
            for value in ['', '*']:
                os.environ['SG_RTC_TARGET'] = value
                self.assertIsNone(RTCBridge.select('adb', value, '5.1', 'raw'))

    def test_cancelled_writer_and_failed_write_leave_no_pending(self):
        pipe = SignalingPipe.__new__(SignalingPipe)
        pipe._lock, pipe._pending, pipe._closed = threading.Lock(), {}, False
        pipe.proc = SimpleNamespace(stdin=io.BytesIO())
        f = Future()
        f.cancel()
        pipe.send({'id': 'retired'}, f)
        self.assertEqual(pipe.proc.stdin.getvalue(), b'')
        pipe.proc.stdin.close()
        with self.assertRaises(ValueError):
            pipe.send({'id': 'failed'}, Future())
        self.assertFalse(pipe._pending)

    async def test_cancelled_waiter_discarded(self):
        bridge = RTCBridge([], None, None)
        event = asyncio.Event()
        loop = asyncio.get_running_loop()
        def send(_msg, _waiter):
            loop.call_soon_threadsafe(event.set)
        bridge.host = SimpleNamespace(send=send, discard=Mock())
        task = asyncio.create_task(bridge.answer('one', 'test'))
        await asyncio.wait_for(event.wait(), 1)
        task.cancel()
        await asyncio.gather(task, return_exceptions=True)
        bridge.host.discard.assert_called_once()
