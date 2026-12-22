"""Deterministic shared encoder feedback checks; no Android or network required."""
import asyncio
import sqlite3
import struct
import threading
import unittest
from types import SimpleNamespace
from unittest.mock import patch

from app import storage
from app.auto_rate import AutoRate
from app.mirror_runtime import ClientSession, StreamNotice


class Stream:
    def __init__(self, policy="shared", uplink=10):
        self.device_id = "test-device"
        self.auto_rate = AutoRate(3_500_000, uplink_mbps=uplink, policy=policy)
        self.scrcpy = SimpleNamespace(auto_rate=self.auto_rate)
        self.encoder = {}
        self.running = True
        self.clients = {}
        self._clients_lock = threading.Lock()
        self.now = 0
        self.sent = []
        self.modes = {}

    def viewer(self, ident, mode="healthy"):
        client = self.clients[ident] = ClientSession(ident, ident, None)
        self.modes[ident] = mode
        return client

    def _send_control_to(self, source, request):
        kind, rate = struct.unpack(">BI", request)
        assert source is self.scrcpy and kind == 125
        self.sent.append(rate)
        return True

    async def tick(self, n=1, *, video_bytes_per_second=1000):
        for _ in range(n):
            self.now += 1
            self.auto_rate.total_bytes += video_bytes_per_second
            await self.auto_rate.tick(self, self.scrcpy, self.now)
            for ident, client in self.clients.items():
                while not client.queue.empty():
                    message = await client.get_frame()
                    if not isinstance(message, StreamNotice) or message.payload["type"] != "rate_probe":
                        continue
                    mode = self.modes[ident]
                    sample = self.auto_rate.samples[ident]
                    token = message.payload["token"]
                    assert sample.begin_send(token)
                    sample.finish_send(token, self.now)
                    if mode != "silent":
                        ack = {"token": token, "loss": mode == "loss"}
                        if isinstance(mode, dict):
                            ack.update(mode)
                        sample.ack(
                            ack,
                            self.now + (0.65 if mode == "late" or isinstance(mode, dict) else 0.02),
                            client.rtc_active,
                        )


class AdaptiveRateChecks(unittest.IsolatedAsyncioTestCase):
    async def test_shared_media_ignores_slow_signaling_and_isolates_one_weak_viewer(self):
        stream = Stream(uplink=50)
        for name in "abc":
            stream.viewer(name, {"media": {"received": 200, "lost": 0, "rttMs": 180}}).rtc_active = True
        await stream.tick(8)
        weak = {"media": {"received": 198, "lost": 2, "rttMs": 300, "nack": 5}}
        stream.modes["a"] = weak
        await stream.tick(10)
        self.assertEqual(stream.sent, [])
        stream.modes["b"] = weak
        await stream.tick(5)
        self.assertLess(stream.auto_rate.target, 3_500_000)
        stream.modes["b"] = stream.modes["c"]
        await stream.tick(4)
        reduced = stream.auto_rate.target
        await stream.tick(14)
        self.assertEqual(stream.auto_rate.target, reduced)
        stream.modes["a"] = stream.modes["c"]
        await stream.tick(22)
        self.assertEqual(stream.auto_rate.target, 3_500_000)

    async def test_idle_media_windows_or_missing_signaling_cannot_drive_rate(self):
        for mode in ({"media": None}, {"media": {"received": 0, "lost": 0}}, "silent"):
            stream = Stream()
            stream.viewer("a", {"media": {"received": 100, "lost": 0}}).rtc_active = True
            await stream.tick(5)
            stream.auto_rate.target = 1_500_000
            stream.auto_rate.recover_at = stream.now + 4
            stream.modes["a"] = mode
            await stream.tick(18)
            self.assertEqual(stream.sent, [])

    async def test_one_quiet_window_cannot_reverse_a_shared_budget_cut(self):
        stream = Stream(uplink=4.5)
        for viewer in ("a", "b", "c"):
            stream.viewer(viewer)
        await stream.tick(12, video_bytes_per_second=220_000)
        self.assertEqual(stream.auto_rate.target, 500_000)
        for _ in range(4):
            await stream.tick(3, video_bytes_per_second=80_000)
            await stream.tick(3, video_bytes_per_second=220_000)
        self.assertEqual(stream.auto_rate.target, 500_000)
        self.assertNotIn(700_000, stream.sent)
        stream.clients.pop("c")
        stream.clients.pop("b")
        await stream.tick(22, video_bytes_per_second=120_000)
        self.assertEqual(stream.auto_rate.target, 3_500_000)

    async def test_healthy_single_and_grid_or_legacy_peer_hold_rate(self):
        for mode in ("healthy", "silent"):
            with self.subTest(mode=mode):
                stream = Stream()
                stream.viewer("single")
                stream.viewer("grid", mode).grid_view = True
                await stream.tick(15)
                self.assertEqual(stream.auto_rate.target, 3_500_000)
                self.assertEqual(stream.sent, [])
                self.assertIsNotNone(stream.auto_rate.samples["single"].received)
                self.assertEqual(stream.auto_rate.samples["grid"].received is None, mode == "silent")

    async def test_one_stale_responder_does_not_suppress_recovery(self):
        stream = Stream()
        stream.viewer("stale")
        await stream.tick(3)
        stream.modes["stale"] = "silent"
        await stream.tick(14)
        previous = stream.auto_rate.target
        since = len(stream.sent)
        self.assertLess(previous, 3_500_000)  # sole known viewer times out
        stream.viewer("healthy")
        await stream.tick(65)
        self.assertEqual(stream.auto_rate.target, 3_500_000)
        self.assertEqual(stream.encoder["limit_source"], "preset")
        steps = [previous, *stream.sent[since:]]
        self.assertEqual(steps, sorted(steps))

    async def test_shared_proven_timeouts_still_lower_rate(self):
        stream = Stream()
        for ident in ("a", "b", "c"):
            stream.viewer(ident)
        await stream.tick(3)
        stream.modes.update(a="silent", b="silent")
        await stream.tick(8)
        self.assertLess(stream.auto_rate.target, 2_600_000)  # below the ordinary three-viewer cap
        self.assertIsNotNone(stream.auto_rate.samples["c"].received)

    async def test_positive_rtt_loss_and_queue_evidence_still_lower_rate(self):
        for mode in ("late", "loss", "drops", "queue"):
            with self.subTest(mode=mode):
                stream = Stream()
                stream.viewer("healthy")
                pressured = stream.viewer("pressured")
                await stream.tick(2)
                if mode in ("late", "loss"):
                    pressured.rtc_active = mode == "loss"
                    stream.modes["pressured"] = mode
                elif mode == "drops":
                    pressured.drops += 1
                else:
                    pressured.queue = asyncio.Queue(maxsize=1)
                    pressured.queue.put_nowait(b"frame")
                await stream.tick(7)
                self.assertTrue(any(target < 3_500_000 for target in stream.sent))
                self.assertIsNotNone(stream.auto_rate.samples["healthy"].received)

    async def test_stale_rtt_sample_does_not_latch_explicit_congestion_indefinitely(self):
        stream = Stream()
        stream.viewer("healthy")
        stream.viewer("affected", "late")
        await stream.tick(8)
        self.assertLess(stream.auto_rate.target, 3_500_000)
        stream.modes["affected"] = "silent"
        await stream.tick(65)
        self.assertEqual(stream.auto_rate.target, 3_500_000)

    async def test_older_viewers_still_count_toward_actual_fanout_budget(self):
        stream = Stream()
        stream.viewer("first", "silent")
        stream.viewer("second", "silent")
        # 6 Mbps actual compressed output for each viewer, above 8 Mbps combined budget.
        await stream.tick(10, video_bytes_per_second=750_000)
        self.assertLess(stream.auto_rate.target, 3_500_000)
        await stream.tick(65)
        self.assertEqual(stream.auto_rate.target, 3_500_000)

    async def test_controller_first_keeps_probing_spectators_and_follows_takeover(self):
        stream = Stream("controller_first", uplink=50)
        pilot = stream.viewer("pilot")
        pilot.linked_control_id = "control-1"
        other = stream.viewer("second-tab", "loss")
        other.username, other.linked_control_id, other.rtc_active = pilot.username, "control-2", True
        third = stream.viewer("other-user", "late")
        with patch.object(storage, "active_control_owner", return_value=(pilot.username, "control-1")) as lock:
            await stream.tick(12)
            self.assertEqual(stream.sent, [])  # same-account and other-user spectators must not vote
            self.assertGreaterEqual(stream.auto_rate.samples[other.id].bad, 2)
            self.assertGreaterEqual(stream.auto_rate.samples[third.id].bad, 2)
            lock.return_value = (pilot.username, "control-2")
            await stream.tick(8)
            self.assertLess(stream.auto_rate.target, 3_500_000)  # new owner's RTC loss
            lock.return_value = (pilot.username, pilot.id)  # admin transfer using video ID
            await stream.tick(65)
            self.assertEqual(stream.auto_rate.target, 3_500_000)
            stream.modes[pilot.id] = "silent"
            stream.modes[other.id] = stream.modes[third.id] = "healthy"
            await stream.tick(12)
            self.assertLess(stream.auto_rate.target, 3_500_000)  # supported controller's timeout

    async def test_unresolved_controller_uses_shared_feedback(self):
        for case in ("none", "wrong-owner", "unknown-id", "ambiguous", "grid", "unsupported", "read-error"):
            with self.subTest(case=case):
                stream = Stream("controller_first", uplink=50)
                pilot = stream.viewer("a", "silent" if case == "unsupported" else "healthy")
                pilot.linked_control_id, pilot.grid_view = "bound", case == "grid"
                second = stream.viewer("b", "late")
                if case == "ambiguous":
                    second.username, second.linked_control_id = pilot.username, "bound"
                owner = {"none": None, "wrong-owner": ("another", "bound"),
                         "unknown-id": (pilot.username, "unbound")}.get(case, (pilot.username, "bound"))
                with patch.object(storage, "active_control_owner", return_value=owner,
                                  side_effect=sqlite3.OperationalError if case == "read-error" else None):
                    await stream.tick(8)
                self.assertLess(stream.auto_rate.target, 3_500_000)

    async def test_controller_first_keeps_all_viewers_in_rate_and_queue_guards(self):
        stream = Stream("controller_first")
        pilot = stream.viewer("a")
        spectator = stream.viewer("b")
        with patch.object(storage, "active_control_owner", return_value=(pilot.username, pilot.id)):
            await stream.tick(4)
            self.assertEqual(stream.sent, [])
            stream.viewer("c", "silent")
            await stream.tick(3)
            self.assertEqual(stream.auto_rate.target, 2_600_000)  # 80% of 10 Mbps over 3 viewers
            spectator.drops += 1
            await stream.tick(2)
            self.assertLess(stream.auto_rate.target, 2_600_000)
            await stream.tick(30)
            self.assertEqual(stream.auto_rate.target, 2_600_000)
            await stream.tick(10, video_bytes_per_second=750_000)  # actual fanout exceeds budget
            self.assertLess(stream.auto_rate.target, 2_600_000)

    async def test_default_and_single_viewer_never_lookup_controller(self):
        with patch.object(storage, "active_control_owner") as reads:
            shared = Stream()
            shared.viewer("a")
            shared.viewer("b", "late")
            await shared.tick(10)
            self.assertLess(shared.auto_rate.target, 3_500_000)
            single = Stream("controller_first")
            single.viewer("a", "late")
            await single.tick(10)
            self.assertLess(single.auto_rate.target, 3_500_000)
            reads.assert_not_called()

    async def test_no_stale_encoder_update_while_reading_lease(self):
        stream = Stream("controller_first", uplink=1)
        stream.viewer("a")
        stream.viewer("b")
        loop = asyncio.get_running_loop()
        entered, release = asyncio.Event(), threading.Event()

        def slow_read(_):
            loop.call_soon_threadsafe(entered.set)
            if not release.wait(timeout=2):
                raise AssertionError("test did not release lease read")
            return ("a", "a")

        with patch.object(storage, "active_control_owner", side_effect=slow_read) as reads:
            worker = asyncio.create_task(stream.auto_rate.tick(stream, stream.scrcpy, 1))
            try:
                await asyncio.wait_for(entered.wait(), timeout=2)
                await stream.auto_rate.tick(stream, stream.scrcpy, 3)  # second viewer monitor
                reads.assert_called_once()
                stream.scrcpy = object()  # restart while lookup is pending
            finally:
                release.set()
                await worker
        self.assertFalse(stream.auto_rate.busy)
        self.assertEqual(stream.sent, [])

    async def test_unqueued_probe_does_not_start_a_timeout(self):
        stream = Stream()
        viewer = stream.viewer("one")
        await stream.tick()
        last = stream.auto_rate.samples["one"].sent
        with patch.object(viewer, "push_notice", return_value=False):
            await stream.tick(8)
        self.assertEqual(stream.auto_rate.samples["one"].token, "")
        self.assertEqual(stream.auto_rate.samples["one"].sent, last)
        self.assertEqual(stream.sent, [])


if __name__ == "__main__":
    unittest.main()
