"""Transport-scoped auto-rate, output measurement, and video-probe regressions."""
import asyncio
import math
import struct
import threading
import unittest
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

from app import auto_rate, mirror_runtime, mirror_websocket, storage
from app.mirror_runtime import ClientSession
from scrcpy import Scrcpy
from tools.check_auto_rate import Stream


class RateLifecycleChecks(unittest.IsolatedAsyncioTestCase):
    async def test_one_monitor_per_transport_survives_viewer_departure(self):
        settings = {"video_bandwidth_profile": "h264:auto"}
        with patch.object(storage, "get_settings", return_value=settings), \
                patch.object(storage, "get_setting", side_effect=lambda _, default="": default), \
                patch.object(mirror_runtime.adb_monitor, "ensure_connected", AsyncMock(return_value={"ok": True})), \
                patch.object(mirror_runtime.adb_monitor, "rotation_interval", 0), \
                patch.object(mirror_runtime, "release_control_lock", return_value=True), \
                patch.object(Scrcpy, "scrcpy_start", return_value=True), \
                patch.object(Scrcpy, "scrcpy_stop", return_value=True):
            loop = asyncio.get_running_loop()
            session = mirror_runtime.MirrorSession("test-device", "fixture", loop)
            opts = dict(session.video_options)
            try:
                with patch.object(session, "_wait_for_stream_health", AsyncMock(return_value=True)), \
                        patch.object(session, "prime_client"):
                    self.assertTrue(await session.start(opts))
                    task = session._rate_monitor_task
                    self.assertIsNotNone(task)
                    viewers = [ClientSession(ident, ident, None) for ident in ("a", "b")]
                    for client in viewers:
                        self.assertTrue(session.attach_client(client))
                    session.remove_client(viewers[1].id)
                    self.assertIs(session._rate_monitor_task, task)
                    self.assertFalse(task.done())
                    self.assertTrue(await session.start(opts, force_restart=True))
                    self.assertIsNot(session._rate_monitor_task, task)
                    await asyncio.gather(task, return_exceptions=True)
                    self.assertTrue(task.done())
                    current = session._rate_monitor_task
                    await session.stop()
                    await asyncio.gather(current, return_exceptions=True)
                    self.assertIsNone(session._rate_monitor_task)
            finally:
                if session.running:
                    await session.stop()

    async def test_public_auto_budget_counts_active_viewers_without_enforcing_admission(self):
        from app.mirror_manager import exposed_snapshot

        with patch.object(storage, "get_settings", return_value={}), \
                patch.object(storage, "get_lock", return_value=None):
            session = mirror_runtime.MirrorSession("test-device", "fixture", asyncio.get_running_loop())
            rate = auto_rate.AutoRate(3_500_000, uplink_mbps=0.5)
            session.scrcpy = SimpleNamespace(auto_rate=rate)
            session.running = True
            session.encoder = {"mode": "auto", "bitrate": rate.target, "uplink_mbps": 0.5, "auto_rate": True}
            session.reserve_viewer("reserved")

            def budget(count, maximum=4, minimum=100_000, effective=400_000):
                snapshot = exposed_snapshot(session, "opaque-device")
                self.assertEqual(snapshot["device_id"], "opaque-device")
                self.assertEqual(snapshot["pending_viewers"], 1)
                self.assertEqual(snapshot["video"]["encoder"]["auto_budget"], {
                    "effective_bps": effective, "active_viewers": count, "minimum_bps": minimum,
                    "max_viewers_at_minimum": maximum, "insufficient": count > maximum,
                })

            budget(0)
            with patch.object(session, "prime_client"):
                for i in range(4):
                    self.assertTrue(session.attach_client(ClientSession(str(i), "viewer", None)))
                budget(4)  # Equality is sustainable at the target floor.
                fifth = ClientSession("fifth", "viewer", None)
                fifth.grid_view = True  # All actual video links share this device's budget.
                self.assertTrue(session.attach_client(fifth))
                budget(5)  # Admission/playback are unchanged even when it cannot fit.
                self.assertEqual(rate.decide(5, True, False, 1), 100_000)
                fifth.terminate()
                budget(4)  # A closing socket cannot hold the warning for the next viewer.
                session.remove_client("fifth")
                self.assertTrue(session.attach_client(ClientSession("replacement", "viewer", None)))
                budget(5)

            session.scrcpy = SimpleNamespace(auto_rate=auto_rate.AutoRate(3_500_000))
            budget(5, maximum=80, effective=8_000_000)
            session.scrcpy = SimpleNamespace(auto_rate=auto_rate.AutoRate(70_000, uplink_mbps=0.5))
            budget(5, maximum=5, minimum=70_000)
            self.assertNotIn("auto_budget", session.encoder, "the status does not mutate encoder configuration")
            session.scrcpy = SimpleNamespace()  # fixed/legacy transport has no adaptive rate controller
            self.assertNotIn("auto_budget", exposed_snapshot(session, "opaque-device")["video"]["encoder"])
            session.running = False
            self.assertNotIn("encoder", exposed_snapshot(session, "opaque-device")["video"])

    async def test_cancellation_waiting_for_wire_does_not_lose_commit_or_overlap(self):
        for retired in (False, True):
            with self.subTest(retired=retired):
                stream = Stream()
                stream.encoder["bitrate"] = 3_500_000
                stream.viewer("a")
                peer = stream.viewer("b")
                await stream.tick(3)
                peer.drops += 1
                loop = asyncio.get_running_loop()
                wired, release = asyncio.Event(), threading.Event()

                def write(source, packet):
                    self.assertEqual(struct.unpack(">BI", packet), (125, 2_400_000))
                    stream.sent.append(2_400_000)  # actual socket write succeeds here
                    loop.call_soon_threadsafe(wired.set)
                    return release.wait(timeout=2)

                with patch.object(stream, "_send_control_to", side_effect=write) as send:
                    pending = asyncio.create_task(stream.auto_rate.tick(stream, stream.scrcpy, 4))
                    try:
                        await asyncio.wait_for(wired.wait(), timeout=2)
                        completion = stream.auto_rate._rate_write
                        pending.cancel()
                        with self.assertRaises(asyncio.CancelledError):
                            await pending
                        del stream.clients[peer.id]
                        if retired:
                            stream.scrcpy = object()
                            stream.encoder = {"bitrate": 1_500_000}
                        await stream.auto_rate.tick(stream, stream.scrcpy, 7)
                        send.assert_called_once()  # still one in-flight request
                    finally:
                        release.set()
                    await asyncio.wait_for(completion, timeout=2)
                if retired:
                    self.assertEqual(stream.encoder["bitrate"], 1_500_000)
                    self.assertEqual(stream.auto_rate.target, 3_500_000)
                else:
                    self.assertEqual(stream.encoder["bitrate"], 2_400_000)
                    self.assertEqual(stream.auto_rate.target, 2_400_000)
                    stream.now = 7
                    await stream.tick(25)
                    self.assertEqual(stream.auto_rate.target, 3_500_000)
                    self.assertEqual(stream.encoder["bitrate"], 3_500_000)

    async def test_recovery_commands_do_not_blind_measurement_to_persistent_overshoot(self):
        stream = Stream()
        stream.viewer("a")
        stream.viewer("b")
        stream.auto_rate.target = 700_000
        stream.auto_rate.recover_at = 6
        await stream.tick(5)
        await stream.tick(1, video_bytes_per_second=750_000)
        self.assertGreater(stream.auto_rate.target, 700_000)
        since = len(stream.sent)
        await stream.tick(18, video_bytes_per_second=750_000)  # ~12 Mbps fanout, 8 Mbps effective budget
        self.assertEqual(stream.auto_rate.measured_bps, 6_000_000)
        self.assertLessEqual(stream.auto_rate.target, 700_000)
        self.assertLess(max(stream.sent[since:]), 2_000_000)
        await stream.tick(65)  # actual pressure abates; recovery remains possible
        self.assertEqual(stream.auto_rate.target, 3_500_000)

    async def test_transient_actual_overage_does_not_downshift_twice_from_one_window(self):
        stream = Stream()
        stream.viewer("a")
        stream.viewer("b")
        await stream.tick(4, video_bytes_per_second=750_000)  # 12 Mbps, effective budget 8 Mbps
        self.assertEqual(stream.sent, [2_400_000])
        old_window = stream.auto_rate.window
        await stream.tick(2, video_bytes_per_second=15_000)
        self.assertEqual(stream.auto_rate.window, old_window)
        self.assertEqual(stream.sent, [2_400_000], "cached overage cannot cut the bitrate a second time")
        await stream.tick(32, video_bytes_per_second=15_000)
        self.assertEqual(stream.auto_rate.target, 3_500_000)
        self.assertEqual(stream.sent, sorted(stream.sent))

    async def test_sustained_actual_overage_cuts_once_per_fresh_window(self):
        stream = Stream()
        stream.viewer("a")
        stream.viewer("b")
        changes = []
        for t in range(1, 16):
            previous = stream.auto_rate.target
            await stream.tick(video_bytes_per_second=750_000)
            if stream.auto_rate.target != previous:
                changes.append((t, stream.auto_rate.target))
        self.assertEqual(changes, [(4, 2_400_000), (7, 1_600_000), (10, 1_100_000), (13, 700_000)])

    async def test_consumed_hot_measurement_still_blocks_recovery_without_masking_drops(self):
        stream = Stream()
        stream.viewer("a")
        stream.viewer("b")
        await stream.tick(4, video_bytes_per_second=750_000)
        stream.auto_rate.recover_at = 0  # isolate the measurement gate from the ordinary cooldown
        await stream.tick(2)
        self.assertEqual(stream.sent, [2_400_000])

        stream = Stream()
        stream.viewer("a")
        peer = stream.viewer("b")
        await stream.tick(4, video_bytes_per_second=750_000)
        peer.drops += 1
        await stream.tick(2)
        self.assertEqual(stream.auto_rate.measured_bps, 6_000_000)
        self.assertEqual(stream.sent, [2_400_000, 1_600_000], "fresh drop can cut while measured window is cached")

    async def test_fanout_reprojects_the_sample_but_preserves_share_after_it_is_consumed(self):
        stream = Stream()
        stream.viewer("a")
        await stream.tick(4, video_bytes_per_second=750_000)
        self.assertEqual(stream.sent, [])  # one viewer: measured 6 Mbps below 8 Mbps
        old_window = stream.auto_rate.window
        stream.viewer("b")
        await stream.tick(1)
        self.assertEqual(stream.auto_rate.window, old_window)
        self.assertEqual(stream.sent, [2_400_000], "joining makes an unused sample hot without waiting")

        stream = Stream()
        stream.viewer("a")
        stream.viewer("b")
        await stream.tick(4, video_bytes_per_second=750_000)
        stream.viewer("c")
        stream.viewer("d")
        await stream.tick(2)
        self.assertEqual(stream.auto_rate.measured_bps, 6_000_000)
        self.assertEqual(stream.sent, [2_400_000, 2_000_000], "share cap applies, not a second proportional cut")

    async def test_cached_overage_does_not_keep_restarting_cooldown_at_the_floor(self):
        stream = Stream()
        stream.viewer("a")
        stream.viewer("b")
        stream.auto_rate.target = 500_000
        await stream.tick(4, video_bytes_per_second=750_000)
        self.assertEqual(stream.auto_rate.recover_at, 9)
        await stream.tick(2, video_bytes_per_second=750_000)
        self.assertEqual(stream.auto_rate.recover_at, 9)
        self.assertEqual(stream.sent, [])

    async def test_failed_wire_write_can_retry_same_budget_evidence(self):
        stream = Stream()
        stream.viewer("a")
        stream.viewer("b")
        committed_write = stream._send_control_to
        with patch.object(stream, "_send_control_to", side_effect=[False, True]) as send:
            await stream.tick(4, video_bytes_per_second=750_000)
            self.assertEqual(stream.auto_rate.target, 3_500_000)
            await stream.tick()
            self.assertEqual(stream.auto_rate.target, 2_400_000)
            self.assertEqual(send.call_count, 2)
        with patch.object(stream, "_send_control_to", wraps=committed_write) as send:
            await stream.tick(2)
            self.assertEqual(stream.auto_rate.target, 2_400_000)
            send.assert_not_called()

    async def test_variable_database_delay_is_not_network_delay(self):
        stream = Stream("controller_first", uplink=50)
        pilot = stream.viewer("pilot")
        pilot.linked_control_id = "leased"
        stream.viewer("watch")
        clock = SimpleNamespace(now=0.0)
        mono = SimpleNamespace(monotonic=lambda: clock.now)

        def read(_):
            if clock.now >= 3:
                clock.now += 0.160
            return pilot.username, pilot.linked_control_id

        with patch.object(auto_rate, "time", mono), patch.object(storage, "active_control_owner", side_effect=read):
            for sec in range(1, 13):
                clock.now = sec
                await stream.auto_rate.tick(stream, stream.scrcpy)
                for client in stream.clients.values():
                    frame = await client.get_frame()
                    sample = stream.auto_rate.samples[client.id]
                    token = frame.payload["token"]
                    self.assertTrue(sample.begin_send(token))
                    sample.finish_send(token, clock.now)
                    sample.ack({"token": token}, clock.now + .020, False)
        self.assertEqual(stream.sent, [])
        self.assertAlmostEqual(stream.auto_rate.samples[pilot.id].baseline, .020)

    async def test_probe_uses_video_socket_handoff_not_queue_or_async_send_wait(self):
        clock = SimpleNamespace(now=1.0)
        mono = SimpleNamespace(monotonic=lambda: clock.now)
        beginning, unblock = asyncio.Event(), asyncio.Event()
        sent = []

        async def send_json(payload):
            sent.append(payload)
            beginning.set()
            await unblock.wait()

        ws = SimpleNamespace(send_json=send_json)
        stream = Stream()
        client = stream.viewer("a")
        sample = stream.auto_rate.samples[client.id] = auto_rate.Feedback()
        sample.enqueue("first", clock.now)
        sample.ack({"token": "first"}, clock.now, False)
        self.assertIsNone(sample.received)  # cannot use a matching but unsent ticket
        client.push_notice({"type": "rate_probe", "token": "stale"})
        client.push_notice({"type": "rate_probe", "token": "first"})
        clock.now += 0.18  # time waiting behind media is not counted
        with patch.object(mirror_websocket, "time", mono):
            task = asyncio.create_task(
                mirror_websocket._video_sender(ws, client, stream.device_id, {"username": "a"},
                                               SimpleNamespace(), stream)
            )
            try:
                await asyncio.wait_for(beginning.wait(), timeout=2)
                self.assertEqual(sent, [{"type": "rate_probe", "token": "first"}])
                clock.now += 0.18  # ASGI send still awaits local completion
                self.assertIsNone(sample.sent)
                unblock.set()
                for _ in range(20):
                    if sample.sent is not None:
                        break
                    await asyncio.sleep(0)
                self.assertEqual(sample.sent, clock.now)
                sample.ack({"token": "first"}, clock.now + .020, False)
                self.assertAlmostEqual(sample.baseline, .020)
            finally:
                task.cancel()
                await asyncio.gather(task, return_exceptions=True)

    async def test_early_ack_accepts_loss_without_learning_a_false_rtt(self):
        feedback = auto_rate.Feedback()
        feedback.enqueue("p", 1)
        self.assertTrue(feedback.begin_send("p"))
        feedback.ack({"token": "p", "loss": True}, 1.5, True)
        feedback.finish_send("p", 2)
        self.assertEqual(feedback.received, 1.5)
        self.assertEqual(feedback.bad, 1)
        self.assertTrue(math.isinf(feedback.baseline))
        self.assertIsNone(feedback.sent)


if __name__ == "__main__":
    unittest.main()
