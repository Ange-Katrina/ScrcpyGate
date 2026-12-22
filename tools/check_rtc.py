"""Offline RTC tests. No physical device, network connection, or live database."""
import asyncio
import io
import os
import threading
import unittest
from concurrent.futures import Future
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock, patch

from app import rtc_turn, runtime_settings as rt
from app.devices import device_payload
from app.mirror_runtime import ClientSession, StreamNotice, StreamReset
from app.mirror_websocket import _VideoStreamState, _video_sender
from app.rtc_bridge import GatewayStream, RTCBridge, RTCSetupError, SignalingPipe
from scrcpy import Scrcpy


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

    async def test_one_restart_requires_direct_live_current_peer(self):
        async def restart(epoch=8):
            await self.state.signal({"type": "rtc_offer", "restart": True, "rtc_epoch": epoch, "sdp": "again"},
                                    self.client, self.session)

        await restart()
        self.assertIsNone(self.state.negotiation)
        await self.send("rtc_offer")
        await self.state.negotiation
        await self.client.get_frame()
        await restart()
        await self.send("rtc_playing")
        await restart(7)
        self.state.turn_requested = True
        await restart()
        self.state.turn_requested = False
        self.assertFalse(self.state.restarted)
        await restart()
        await restart()
        await self.state.negotiation
        self.assertEqual(self.bridge.answer.await_count, 2)
        self.bridge.answer.assert_awaited_with("one", "again", restart=True)
        self.assertTrue(self.client.rtc_active)
        self.assertEqual((await self.client.get_frame()).payload,
                         {"type": "rtc_answer", "rtc_epoch": 8, "sdp": "reply", "restart": True})
        await self.state.release_rtc(self.client)

    async def test_sync_requires_answer_current_epoch_and_live_peer(self):
        self.session.request_sync_frame = Mock()
        await self.send('rtc_connected')
        await self.send('rtc_offer')
        await self.state.negotiation
        await self.send('rtc_connected', 7)
        self.session._current_video_generation.return_value = 9
        await self.send('rtc_connected')
        self.session._current_video_generation.return_value = 8
        await self.send('rtc_refresh')
        self.session.request_sync_frame.assert_not_called()
        await self.send('rtc_connected')
        await self.send('rtc_connected')
        self.session.request_sync_frame.assert_called_once_with()
        self.assertFalse(self.client.rtc_active)
        await self.send('rtc_playing')
        self.session.request_sync_frame.reset_mock()
        await self.send('rtc_refresh')
        await self.send('rtc_refresh')
        self.session.request_sync_frame.assert_called_once_with(stalled=True)
        await self.state.release_rtc(self.client)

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

    async def test_fallback_primes_before_slow_peer_cleanup(self):
        await self.send("rtc_offer")
        await self.state.negotiation
        await self.send("rtc_playing")
        started, ready = asyncio.Event(), asyncio.Event()

        async def detach(_):
            started.set()
            await ready.wait()

        self.bridge.detach.side_effect = detach
        result = asyncio.create_task(self.send("rtc_fallback"))
        try:
            await asyncio.wait_for(started.wait(), 1)
            self.assertFalse(self.client.rtc_active)
            self.assertFalse(result.done())
            self.session.prime_client.assert_called_once_with(self.client, reason="rtc_fallback")
        finally:
            ready.set()
            await result

    async def test_previous_generation_fallback_does_not_prime_new_stream(self):
        await self.send("rtc_offer")
        await self.state.negotiation
        await self.send("rtc_playing")
        self.session._current_video_generation.return_value = 9
        await self.send("rtc_fallback")
        self.session.prime_client.assert_not_called()
        self.bridge.detach.assert_awaited_once_with("one")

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

    async def test_turn_is_separate_per_viewer_and_only_the_browser_credential_is_sent(self):
        browser = {"username": "viewer", "credential": "browser-only"}
        gateway = {"username": "peer", "credential": "gateway-only"}
        sdp = "a=candidate:0 1 udp 1 192.0.2.1 52222 typ relay\r\n"
        with (
            patch.object(rtc_turn, "available", return_value=True),
            patch.object(rtc_turn, "issue_pair", new=AsyncMock(return_value=(browser, gateway))) as issue,
        ):
            await self.send("rtc_turn", 7)
            self.assertIsNone(self.state.negotiation)
            await self.send("rtc_turn")
            await self.send("rtc_turn")
            await self.send("rtc_offer")  # not yet provisioned
            await self.state.negotiation
            issue.assert_awaited_once()
        notice = (await self.client.get_frame()).payload
        self.assertEqual(notice, {"type": "rtc_turn", "rtc_epoch": 8, "iceServers": [browser]})
        self.bridge.answer.return_value = sdp
        await self.state.signal({"type": "rtc_offer", "rtc_epoch": 8, "sdp": sdp}, self.client, self.session)
        await self.state.negotiation
        self.bridge.answer.assert_awaited_once_with("one", sdp, turn=gateway)
        self.assertIsNone(self.state.turn_server)
        self.assertTrue(self.state.answered)
        await self.send("rtc_playing")
        self.assertTrue(self.client.rtc_active)
        await self.state.release_rtc(self.client)
        self.assertFalse(self.state.turn_requested)

    async def test_turn_denied_on_lan_and_fails_closed_on_upstream_error(self):
        with (
            patch.object(rtc_turn, "available", return_value=False),
            patch.object(rtc_turn, "issue_pair", new=AsyncMock()) as issue,
        ):
            await self.send("rtc_turn")
            await self.state.negotiation
            issue.assert_not_awaited()
        self.assertIsNone(self.state.bridge)
        self.assertEqual((await self.client.get_frame()).payload["reason"], "turn_unavailable")
        self.assertTrue(self.state.bind_rtc(self.client, self.session, {}))
        with (
            patch.object(rtc_turn, "available", return_value=True),
            patch.object(rtc_turn, "issue_pair", new=AsyncMock(side_effect=ConnectionError())),
        ):
            await self.send("rtc_turn")
            await self.state.negotiation
        self.assertIsNone(self.state.bridge)
        self.assertFalse(self.client.rtc_active)
        self.assertEqual((await self.client.get_frame()).payload["reason"], "turn_credentials")
        self.bridge.answer.assert_not_called()
        self.session.prime_client.assert_not_called()

    async def test_turn_route_fails_if_gateway_returns_direct_candidates(self):
        self.state.turn_requested = True
        self.state.turn_server = {"urls": [rtc_turn._UDP]}
        sdp = "a=candidate:0 1 udp 1 192.0.2.1 52222 typ relay\r\n"
        self.bridge.answer.return_value = sdp + sdp.replace("relay", "host")
        await self.state.signal({"type": "rtc_offer", "rtc_epoch": 8, "sdp": sdp}, self.client, self.session)
        await self.state.negotiation
        self.assertEqual((await self.client.get_frame()).payload["type"], "rtc_fallback")
        self.bridge.detach.assert_awaited_once_with("one")
        self.assertFalse(self.client.rtc_active)

    async def test_turn_runtime_scope_and_redaction(self):
        with (patch.dict(os.environ, SG_TURN_KEY_ID="private-id", SG_TURN_KEY_API_TOKEN="private-token",
                         SG_TURN_TRANSPORT="auto"),
              patch.object(rt, "_live", {"SG_TURN_TRANSPORT": "off", "SG_RTC_ENABLED": True}),
              patch.object(rtc_turn.security, "client_ip", return_value="1.1.1.1")):
            payload = rt.describe("", "", area="quality")
            self.assertTrue(payload["turn_configured"])
            self.assertNotIn("private-token", str(payload))
            self.assertNotIn("private-id", str(payload))
            self.assertFalse(rtc_turn.available(self.client.websocket))
            with self.assertRaises(ValueError):
                await rtc_turn.issue_pair()
            rt._live["SG_TURN_TRANSPORT"] = "tls"
            self.assertTrue(rtc_turn.available(self.client.websocket))
            self.assertEqual(rt.turn_transport(), "tls")
            for values in ({"SG_TURN_TRANSPORT": "bad"}, {"SG_TURN_KEY_API_TOKEN": "secret"}):
                with self.assertRaises(ValueError):
                    rt.validate(values)
            with self.assertRaises(ValueError):
                rt.validate({"SG_TURN_TRANSPORT": "auto"}, device=True)

    async def test_turn_config_and_cloudflare_response(self):
        with patch.dict(os.environ, SG_TURN_KEY_ID="sample", SG_TURN_KEY_API_TOKEN="test-token", SG_TURN_TRANSPORT=""):
            for address, expected in (("127.0.0.1", False), ("10.0.1.6", False), ("::ffff:192.168.1.2", False),
                                      ("unknown", False), ("1.1.1.1", True)):
                with patch.object(rtc_turn.security, "client_ip", return_value=address):
                    self.assertEqual(rtc_turn.available(self.client.websocket), expected)
            async def post(url, *, headers, json):
                self.assertEqual(url, "https://rtc.live.cloudflare.com/v1/turn/keys/sample/credentials/generate-ice-servers")
                self.assertEqual(headers, {"Authorization": "Bearer test-token"})
                self.assertEqual(json, {"ttl": 14400})
                items = [{"urls": ["stun:stun.cloudflare.com:3478"]},
                         {"urls": [rtc_turn._UDP, rtc_turn._TLS, rtc_turn._UDP_ALT, "turn:unrelated.invalid:3478"],
                          "username": "temporary", "credential": "example"}]
                return Mock(json=lambda: {"iceServers": items})
            with patch.object(rtc_turn.httpx.AsyncClient, "post", new=AsyncMock(side_effect=post)) as request:
                browser, gateway = await rtc_turn.issue_pair()
                self.assertEqual(request.await_count, 2)
                for leg in (browser, gateway):
                    self.assertEqual(leg["urls"], [rtc_turn._UDP, rtc_turn._UDP_ALT, rtc_turn._TLS])
                for url in (rtc_turn._TLS, rtc_turn._UDP_ALT):
                    item = {"urls": [url], "username": "temporary", "credential": "example"}
                    self.assertEqual(rtc_turn._server(item)["urls"], [url])
            with patch.object(rtc_turn.httpx.AsyncClient, "post", new=AsyncMock(side_effect=ValueError("sample"))):
                with self.assertRaisesRegex(ConnectionError, "^TURN allocation failed$"):
                    await rtc_turn.issue_pair()

    async def test_late_turn_answer_does_not_affect_a_new_generation(self):
        sdp = "a=candidate:0 1 udp 1 192.0.2.1 52222 typ relay\r\n"
        for fail in (True, False):
            self.session._current_video_generation.return_value = 8
            self.state.turn_requested = True
            self.state.turn_server = {"urls": [rtc_turn._TLS]}

            async def late_answer(*args, **kwargs):
                self.session._current_video_generation.return_value = 9
                if fail:
                    raise ConnectionError()
                return sdp

            self.bridge.answer.side_effect = late_answer
            await self.state.negotiate(self.client, self.session, sdp)
            self.assertFalse(self.state.answered)
            self.assertTrue(self.client.queue.empty())
            self.assertIs(self.state.bridge, self.bridge)

    async def test_turn_retry_is_per_leg_bounded_and_respects_rate_limits(self):
        def response(status, headers=None):
            return rtc_turn.httpx.Response(status, headers=headers, request=rtc_turn.httpx.Request("POST", "https://example.invalid"),
                json={"iceServers": [{"username": "test", "credential": "temporary", "urls": [rtc_turn._TLS]}]})

        with (
            patch.dict(os.environ, SG_TURN_KEY_ID="sample", SG_TURN_KEY_API_TOKEN="test-token", SG_TURN_TRANSPORT="tls"),
            patch.object(rtc_turn.httpx.AsyncClient, "post", new=AsyncMock()) as request,
        ):
            for error in (response(503), rtc_turn.httpx.ConnectTimeout("offline")):
                request.reset_mock()
                request.side_effect = [error, response(200), response(200)]
                self.assertEqual(len(await rtc_turn.issue_pair()), 2)
                self.assertEqual(request.await_count, 3)
            for error in (response(401), response(429), response(503, {"Retry-After": "10"}), rtc_turn.httpx.ReadTimeout("slow")):
                request.reset_mock()
                request.side_effect = [error, response(200), response(200)]
                with self.assertRaises(ConnectionError):
                    await rtc_turn.issue_pair()
                self.assertLessEqual(request.await_count, 2)

    async def test_turn_tls_only_uses_provider_tls_for_both_legs(self):
        def response(name, urls):
            item = {"urls": urls, "username": name, "credential": "temporary"}
            return Mock(json=lambda: {"iceServers": [item]})

        with (
            patch.dict(os.environ, SG_TURN_KEY_ID="sample", SG_TURN_KEY_API_TOKEN="test-token", SG_TURN_TRANSPORT=" TLS "),
            patch.object(rtc_turn.httpx.AsyncClient, "post", new=AsyncMock()) as request,
        ):
            request.side_effect = [response("one", [rtc_turn._UDP, rtc_turn._TLS]), response("two", rtc_turn._TLS)]
            pair = await rtc_turn.issue_pair()
            self.assertEqual({item["username"] for item in pair}, {"one", "two"})
            self.assertTrue(all(item["urls"] == [rtc_turn._TLS] for item in pair))
            request.side_effect = [response("one", rtc_turn._TLS), response("two", [rtc_turn._UDP])]
            with self.assertRaisesRegex(ConnectionError, "^TURN allocation failed$"):
                await rtc_turn.issue_pair()
            os.environ["SG_TURN_TRANSPORT"] = "typo"
            request.reset_mock()
            with self.assertRaises(ValueError):
                await rtc_turn.issue_pair()
            request.assert_not_called()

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

    async def test_upstream_fallback_notice_uses_only_current_generation(self):
        self.session.scrcpy = SimpleNamespace(video_socket=object(), rtc=None,
                                              rtc_fallback_reason="upstream_ice_timeout")
        for epoch in (7, 8):
            self.client.push_notice({"type": "rtc_upstream_fallback", "rtc_epoch": epoch})
        self.client.queue.put_nowait(None)
        ws = AsyncMock()
        await _video_sender(ws, self.client, "fixture", {"username": "user"}, self.state, self.session)
        ws.send_json.assert_awaited_once_with({"type": "rtc_upstream_fallback", "rtc_epoch": 8,
                                              "rtc_fallback_reason": "upstream_ice_timeout"})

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

    def test_per_device_override_respects_deployment_scope(self):
        with patch.dict(os.environ, SG_RTC_TARGET='', SG_RTC_BRIDGE=__file__, SG_RTC_AGENT=__file__,
                        SCRCPY_SERVER_VERSION='3.1'):
            self.assertFalse(RTCBridge.configured('phone'))
            self.assertTrue(RTCBridge.configured('phone', True))
            self.assertIsNotNone(RTCBridge.select('adb', 'phone', '5.1', 'raw', override=True))
            self.assertIsNone(RTCBridge.select('adb', 'phone', '5.1', 'protocol', override=True))
            os.environ['SG_RTC_TARGET'] = 'other'
            self.assertFalse(RTCBridge.configured('phone', True))
            os.environ['SCRCPY_SERVER_VERSION'] = '5.1'
            self.assertTrue(RTCBridge.configured('other'))
            self.assertFalse(RTCBridge.configured('other', False))

    def test_master_switch_stops_new_rtc_peers_without_dropping_existing_peers(self):
        device = {'id': 'test', 'address': 'test', 'webrtc': True}
        other = ClientSession('two', 'viewer', AsyncMock(), rtc_requested=True)
        state = _VideoStreamState()
        self.client.rtc_active = True
        with patch.dict(os.environ, SG_RTC_TARGET='test', SG_RTC_BRIDGE=__file__, SG_RTC_AGENT=__file__,
                        SCRCPY_SERVER_VERSION='5.1'), patch.object(rt, '_live', {'SG_RTC_ENABLED': False}):
            for override in (None, True, False):
                self.assertFalse(RTCBridge.configured('test', override))
                self.assertIsNone(RTCBridge.select('adb', 'test', '5.1', 'raw', override=override))
            self.assertNotIn('rtc_available', device_payload(device, include_address=False))
            self.assertFalse(state.bind_rtc(other, self.session, {}))
            self.assertIs(self.state.bridge, self.bridge)
            self.assertTrue(self.client.rtc_active)
            self.bridge.detach.assert_not_called()
            rt._live['SG_RTC_ENABLED'] = True
            self.assertTrue(device_payload(device, include_address=False)['rtc_available'])
            self.assertTrue(state.bind_rtc(other, self.session, {}))
            self.assertFalse(RTCBridge.configured('test', False))

    async def test_sync_events_are_routed_with_no_handshake_interference(self):
        pipe = SignalingPipe.__new__(SignalingPipe)
        got = asyncio.Event()
        callback = Mock(side_effect=got.set)
        pipe._lock, pipe._pending = threading.Lock(), {}
        pipe._sync_handlers = {"live": (asyncio.get_running_loop(), callback)}
        pipe.events = Mock()
        pipe.proc = SimpleNamespace(stdout=[
            b'{"type":"sync","stream":"retired"}',
            b'{"type":"sync","stream":[]}',
            b'{"type":"sync","stream":"live"}',
        ])
        await asyncio.to_thread(pipe._drain)
        await asyncio.wait_for(got.wait(), 1)
        callback.assert_called_once_with()
        pipe.events.put.assert_called_once_with({"type": "eof"})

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


class GatewayChecks(unittest.TestCase):
    def setUp(self):
        self.enterContext(patch.object(GatewayStream, '_current', None))
        self.enterContext(patch.dict(os.environ, SG_RTC_UDP_PORT='5001'))
        self.launch = self.enterContext(patch('app.rtc_bridge.SignalingPipe'))
        self.gateway = self.launch.return_value
        self.gateway.users = 0
        self.gateway.proc.poll.return_value = None
        self.gateway.expect.return_value = {'port': 5001}

    def test_sync_unsubscribes_only_the_released_capture(self):
        self.gateway._sync_handlers = {}
        self.gateway._lock = threading.Lock()
        a = GatewayStream("bridge", "a" * 32)
        b = GatewayStream("bridge", "b" * 32)
        self.addCleanup(b.stop)
        self.addCleanup(a.stop)
        loop, handler = Mock(), Mock()
        a.on_sync(loop, Mock())
        b.on_sync(loop, handler)
        a.stop()
        a.on_sync(loop, Mock())
        self.assertEqual(self.gateway._sync_handlers, {b.stream: (loop, handler)})
        b.stop()
        self.assertEqual(self.gateway._sync_handlers, {})

    def test_shared_port_and_isolated_streams(self):
        a = GatewayStream('bridge', 'a' * 32)
        b = GatewayStream('bridge', 'b' * 32)
        self.launch.assert_called_once_with(['bridge', 'gateway'])
        self.assertNotEqual(a.stream, b.stream)
        self.assertNotEqual(a.request, b.request)
        self.assertIs(a.gateway, b.gateway)
        calls = self.gateway.send.call_args_list
        self.assertEqual([c.args[0]['stream'] for c in calls], [a.stream, b.stream])
        self.assertEqual([c.args[0]['token'] for c in calls], ['a' * 32, 'b' * 32])
        calls[1].args[1].set_result({'type': 'ready', 'port': 1234})
        with self.assertRaises(TimeoutError):
            a.expect('ready', 0)
        a.stop()
        a.stop()
        self.gateway.stop.assert_not_called()
        with self.assertRaises(ConnectionError):
            a.send({'type': 'offer'})
        self.assertEqual(b.expect('ready', 0)['port'], 1234)
        b.send({'type': 'close', 'peer': 'client'})
        self.gateway.send.assert_called_with({'type': 'close', 'peer': 'client', 'stream': b.stream}, None)
        b.stop()
        self.gateway.stop.assert_called_once_with()
        self.assertIsNone(GatewayStream._current)

    def test_wrong_port_and_failed_stream_start_release_gateway(self):
        self.gateway.expect.return_value = {'port': 5002}
        with self.assertRaises(ConnectionError):
            GatewayStream('bridge', 'a' * 32)
        self.gateway.stop.assert_called_once_with()
        self.assertIsNone(GatewayStream._current)
        self.gateway.expect.return_value = {'port': 5001}
        self.gateway.send.side_effect = BrokenPipeError()
        with self.assertRaises(BrokenPipeError):
            GatewayStream('bridge', 'b' * 32)
        self.assertIsNone(GatewayStream._current)
        self.assertEqual(self.gateway.users, 0)

    def test_public_mapping_is_per_viewer_and_lan_is_used_upstream(self):
        def answer(message, waiter=None):
            if message['type'] == 'offer':
                waiter.set_result({'type': 'answer', 'peer': message['peer'], 'sdp': 'ok'})

        self.gateway.send.side_effect = answer
        with patch.object(rt, '_live', {'SG_RTC_LAN_IP': '192.168.1.2', 'SG_RTC_PUBLIC_HOST': 'rtc.example.com',
                                       'SG_RTC_PUBLIC_PORT': 55001}):
            bridge = RTCBridge([], None, None)
            bridge.host = GatewayStream('bridge', 'a' * 32)
            initial = self.gateway.send.call_args.args[0]
            self.assertEqual(initial['lan'], '192.168.1.2')
            self.assertNotIn('public', initial)
            for port in (55001, 5001):
                rt.install({**rt._live, 'SG_RTC_PUBLIC_PORT': port})
                self.assertEqual(asyncio.run(bridge.answer(str(port), 'offer')), 'ok')
                offer = self.gateway.send.call_args.args[0]
                self.assertEqual((offer['public'], offer['public_port']), ('rtc.example.com', port))
            bridge.host.stop()
            self.launch.assert_called_once()


class StartupChecks(unittest.TestCase):
    def test_custom_agent_paths(self):
        with patch.dict(os.environ, SG_RTC_AGENT="/opt/rtc/phone", SG_RTC_AGENT_AMD64=""):
            _, arm, amd = RTCBridge._helper_paths()
            self.assertEqual(amd, arm.with_name("phone-amd64"))
            os.environ["SG_RTC_AGENT_AMD64"] = "/opt/rtc/emulator"
            self.assertEqual(RTCBridge._helper_paths()[2], arm.with_name("emulator"))

    def test_device_abi_selects_agent_before_push(self):
        bridge = RTCBridge(["adb", "-s", "test"], "host", __file__, os.__file__)
        for abi, expected in ((b"arm64-v8a\n", __file__), (b"x86_64\r\n", os.__file__)):
            with self.subTest(abi=abi), patch("app.rtc_bridge.subprocess.run") as run:
                run.return_value.stdout = abi
                bridge._install_agent()
                self.assertEqual(run.call_args_list[0].args[0], bridge.adb + ["shell", "getprop", "ro.product.cpu.abi"])
                self.assertEqual(run.call_args_list[1].args[0], bridge.adb + ["push", expected, bridge.remote])
                self.assertEqual(run.call_count, 3)

    def test_wrong_abi_or_missing_binary_never_pushes(self):
        bridge = RTCBridge(["adb", "-s", "test"], "host", __file__)
        for abi, stage in ((b"x86_64", "agent_binary_missing"), (b"x86", "agent_abi_unsupported"),
                           (b"", "agent_abi_unsupported"), (b"../arm64-v8a", "agent_abi_unsupported")):
            with self.subTest(abi=abi), patch("app.rtc_bridge.subprocess.run") as run:
                run.return_value.stdout = abi
                with self.assertRaises(RTCSetupError) as caught:
                    bridge._install_agent()
                self.assertEqual(caught.exception.stage, stage)
                run.assert_called_once()

    def test_local_ice_offer_overlaps_device_install(self):
        bridge = RTCBridge(["adb", "-s", "test"], "host", __file__)
        host, agent, mirror = Mock(), Mock(), Mock()
        agent.expect.side_effect = lambda kind, _: {"sdp": "answer"} if kind == "answer" else {}
        gather = threading.Barrier(2, timeout=1)
        installed = threading.Event()

        def local_offer(kind, timeout):
            gather.wait()
            return {"sdp": "offer", "port": 1234}

        def adb_run(args, **_):
            if args[3:5] == ["shell", "getprop"]:
                return SimpleNamespace(stdout=b"arm64-v8a")
            if args[3] == "push":
                gather.wait()
            else:
                self.assertEqual(args[3:6], ["shell", "chmod", "700"])
                installed.set()

        def worker(*_args, **_):
            self.assertTrue(installed.is_set(), "agent launched before its executable was ready")
            return agent

        host.expect.side_effect = local_offer
        module = "app.rtc_bridge."
        with patch(module+"subprocess.run", side_effect=adb_run), \
                patch(module+"GatewayStream", return_value=host), \
                patch(module+"SignalingPipe", side_effect=worker), \
                patch(module+"socket.create_connection", return_value=mirror) as connect:
            bridge.prepare()
        connect.assert_called_once_with(("127.0.0.1", 1234), timeout=2)
        self.assertEqual(bridge.video, mirror)
        host.send.assert_called_once_with({"type": "upstream_answer", "sdp": "answer"})
        self.assertEqual([c.args[0] for c in agent.expect.call_args_list], ["answer", "ice"])

    def test_direct_ice_retry_is_bounded_and_uses_fresh_peers(self):
        for external, fail_again in [(False, False), (False, True), (True, False)]:
            bridge = RTCBridge(["adb", "-s", "test"], "host", "agent")
            h1, a1, h2, a2 = Mock(), Mock(), Mock(), Mock()
            h1.expect.return_value = {"port": 1234, "sdp": "first"}
            h2.expect.return_value = {"port": 2345, "sdp": "second"}
            a1.expect.side_effect = [{"sdp": "answer1"}, TimeoutError()]
            a2.expect.side_effect = [{"sdp": "answer2"}, TimeoutError() if fail_again else {}]
            first, second = Mock(), Mock()
            with (patch.dict(os.environ, SG_RTC_ICE_JSON="[{}]" if external else "[]"),
                  patch.object(bridge, "_install_agent") as install,
                  patch("app.rtc_bridge.GatewayStream", side_effect=[h1, h2]) as launch,
                  patch("app.rtc_bridge.SignalingPipe", side_effect=[a1, a2]) as agents,
                  patch("app.rtc_bridge.socket.create_connection", side_effect=[first, second])):
                if fail_again or external:
                    with self.assertRaisesRegex(RTCSetupError, "upstream_ice"):
                        bridge.prepare()
                else:
                    bridge.prepare()
                    self.assertIs(bridge.video, second)
                install.assert_called_once()
                self.assertEqual(launch.call_count, 1 if external else 2)
                self.assertEqual(agents.call_count, launch.call_count)
                if not external:
                    first.close.assert_called_once()
                    h1.stop.assert_called_once()
                    a1.stop.assert_called_once()
                    a1.expect.assert_called_with("ice", 1.5)
                    a2.expect.assert_called_with("ice", 2.5)
                    self.assertEqual(a2.send.call_args.args[0]["sdp"], "second")

    def test_preparation_error_is_staged_without_sdp(self):
        bridge = RTCBridge([], "host", "agent")
        with patch.object(bridge, "_install_agent"), \
                patch("app.rtc_bridge.GatewayStream", side_effect=TimeoutError("untrusted text")):
            with self.assertRaisesRegex(RTCSetupError, r"^RTC setup failed at bridge_launch$") as failure:
                bridge.prepare()
        self.assertEqual(failure.exception.stage, "bridge_launch")

    def simulate_start(self, *, rtc_failure=True, clean_forward=True, direct_failure=False, prepare_failure=False):
        server = Scrcpy()
        server.device_address = "test"
        bridge = Mock()
        routes, dials, removed, started = [], [], [], []
        stages, stream_exit = [], Mock()
        rtc_started = threading.Event()
        direct_started = threading.Event()
        if prepare_failure:
            failure = RTCSetupError("upstream_ice")
            failure.__cause__ = TimeoutError("private signaling detail")
            bridge.prepare.side_effect = failure

        def android():
            via_rtc = server.rtc is bridge
            process = Mock()
            server.android_process = process
            started.append((via_rtc, process))
            (rtc_started if via_rtc else direct_started).set()

        def connect_rtc():
            self.assertTrue(rtc_started.wait(1))
            if rtc_failure:
                # An Android exit racing the agent handshake must not be
                # published as a live-session exit after the direct retry.
                server._notify_stream_exit("old transport exited")
                raise TimeoutError("agent handshake missing")
            return Mock()

        def setup_forward():
            routes.append(server.rtc is bridge)
            server.local_port = 6700 + len(routes)

        def dial(*, tcp_nodelay, **options):
            self.assertTrue(tcp_nodelay)
            via_rtc = server.rtc is bridge
            self.assertTrue((rtc_started if via_rtc else direct_started).wait(1))
            dials.append((via_rtc, options.get("expect_dummy", False)))
            if direct_failure:
                raise ConnectionError("direct transport did not start")
            return Mock()

        def remove(_adb, target, port):
            self.assertEqual(target, "test")
            removed.append(port)
            return clean_forward

        with patch("scrcpy.RTCBridge.select", return_value=bridge) as select, \
                patch.object(server.adb_manager, "get_device_state", return_value="device"), \
                patch.object(server, "setup_adb_forward", side_effect=setup_forward), \
                patch.object(server, "start_server", side_effect=android), \
                patch.object(server, "push_server_to_device", return_value=True), \
                patch.object(bridge, "connect_video", side_effect=connect_rtc), \
                patch.object(server, "_connect_forward_socket", side_effect=dial), \
                patch("scrcpy._remove_adb_forward", side_effect=remove), \
                patch.object(server, "receive_video_data") as video, \
                patch.object(server, "handle_control_conn"):
            ok = server.scrcpy_start(Mock(), 3000000, stream_exit_callback=stream_exit,
                                     timing_callback=lambda stage, _: stages.append(stage))
            select.assert_called_once()
            self.assertEqual(bridge.connect_video.call_count, 0 if prepare_failure else 1)
            expected = "upstream_ice_timeout" if prepare_failure else "upstream_video" if rtc_failure else None
            self.assertEqual(server.rtc_fallback_reason, expected)
            self.assertEqual(bridge.stop.call_count, int(rtc_failure or prepare_failure))
            if ok:
                server.video_thread.join(1)
                self.assertEqual(server.unexpected_exit_reason, "")
            if ok:
                video.assert_called_once()
                stream_exit.assert_not_called()
                server._notify_stream_exit("active transport exited")
                stream_exit.assert_called_once_with("active transport exited")
            else:
                video.assert_not_called()
                stream_exit.assert_not_called()
            if rtc_failure and started and not prepare_failure:
                started[0][1].terminate.assert_called_once()
            # Capture which forward(s) were removed before retiring the fixture.
            results = (ok, routes, dials, removed.copy(), stages)
            if ok:
                server.scrcpy_stop()
            return results

    def test_agent_handshake_failure_retries_direct_once(self):
        ok, routes, dials, removed, stages = self.simulate_start()
        self.assertTrue(ok)
        self.assertEqual(routes, [True, False])
        self.assertEqual(dials, [(False, True), (False, False)])
        self.assertEqual(removed, [6701])
        self.assertIn("rtc_adb_retry", stages)

    def test_no_direct_retry_if_old_forward_could_not_be_retired(self):
        with patch("scrcpy._remember_orphan_forward"):
            ok, routes, dials, removed, stages = self.simulate_start(clean_forward=False)
        self.assertFalse(ok)
        self.assertEqual(routes, [True])
        self.assertEqual(dials, [])
        self.assertEqual(removed, [6701])
        self.assertNotIn("rtc_adb_retry", stages)

    def test_failed_direct_retry_does_not_start_a_third_attempt(self):
        ok, routes, dials, removed, _ = self.simulate_start(direct_failure=True)
        self.assertFalse(ok)
        self.assertEqual(routes, [True, False])
        self.assertEqual(dials, [(False, True)])
        self.assertEqual(removed, [6701, 6702])

    def test_successful_webrtc_takes_video_before_control(self):
        ok, routes, dials, removed, stages = self.simulate_start(rtc_failure=False)
        self.assertTrue(ok)
        self.assertEqual(routes, [True])
        self.assertEqual(dials, [(True, False)])
        self.assertEqual(removed, [])
        self.assertNotIn("rtc_adb_retry", stages)

    def test_failed_preparation_starts_standard_adb_directly(self):
        ok, routes, dials, removed, stages = self.simulate_start(prepare_failure=True)
        self.assertTrue(ok)
        self.assertEqual(routes, [False])
        self.assertEqual(dials, [(False, True), (False, False)])
        self.assertEqual(removed, [])
        self.assertNotIn("rtc_adb_retry", stages)
