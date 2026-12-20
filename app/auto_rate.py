"""One shared Android encoder. All decisions run on the session event loop."""
import asyncio
import logging
import secrets
import struct
import time
from dataclasses import dataclass


log = logging.getLogger("webscrcpy.auto_rate")


@dataclass
class Feedback:
    token: str = ""
    sent: float = 0
    baseline: float = float("inf")
    received: float = 0
    bad: int = 0
    drops: int = 0

    def ack(self, msg, now, rtc):
        if not self.token or msg.get("token") != self.token:
            return
        self.token = ""
        self.received = now
        rtt = now - self.sent
        self.baseline = min(self.baseline, rtt)
        congested = rtt > self.baseline + .12 or rtt > .45 or (rtc and msg.get("loss") is True)
        self.bad = min(3, self.bad + 1) if congested else 0


class AutoRate:
    def __init__(self, ceiling, original_source="preset", uplink_mbps=10):
        self.original_source = original_source
        self.ceiling = self.target = ceiling
        self.budget = round(uplink_mbps * 800_000)  # 20% headroom for overhead and bursts
        self.next_tick = self.recover_at = 0
        self.busy = False
        self.samples = {}
        self.total_bytes = 0  # Written by the video reader only.
        self.window = None
        self.over_budget = False

    def measure(self, count, now):
        # Sample compressed video, not the configured target. Hardware encoders
        # may overshoot, especially during motion. Never hold media for sampling.
        total = self.total_bytes
        if not self.window or count != self.window[0]:
            self.window = count, now, total
            self.over_budget = False
        _, start, previous = self.window
        if now - start >= 2.9:
            bps = (total - previous) * 8 / (now - start)
            self.over_budget = bps * count > self.budget * 1.10
            self.window = count, now, total
        return self.over_budget

    def decide(self, count, congested, healthy, now):
        floor = min(500_000, self.ceiling)
        share = max(100_000, self.budget // max(1, count) // 100_000 * 100_000)
        limit = min(self.ceiling, share)
        if congested:
            self.recover_at = now + 5
            return min(limit, max(min(floor, self.target), (self.target * 7 // 10) // 100_000 * 100_000))
        if self.target >= limit:
            self.recover_at = now + 3
            return limit
        if healthy and now >= self.recover_at:
            self.recover_at = now + 2
            return min(limit, self.target + max(200_000, self.target // 400_000 * 100_000))
        return self.target

    async def tick(self, session, source, now):
        if self.busy or now < self.next_tick:
            return
        self.next_tick = now + .95
        with session._clients_lock:
            clients = [c for c in session.clients.values() if not c.terminated]
        if not clients:
            return
        active = {c.id for c in clients}
        self.samples = {k: v for k, v in self.samples.items() if k in active}
        bad, healthy = self.measure(len(clients), now), True
        for c in clients:
            sample = self.samples.setdefault(c.id, Feedback(drops=c.drops))
            age = now - sample.sent if sample.token else 0
            bad |= sample.bad >= 2 or age > 1.5 or c.drops > sample.drops or c.queue.full()
            healthy &= bool(sample.received and now - sample.received < 2.5 and not sample.bad)
            sample.drops = c.drops
            # Never displace a frame with a probe or queue probes behind one another.
            if (not sample.token or age > 3) and c.queue.empty():
                sample.token, sample.sent = secrets.token_hex(8), now
                c.push_notice({"type": "rate_probe", "token": sample.token})
        rate = self.decide(len(clients), bad, healthy, now)
        if rate == self.target:
            return
        self.busy = True
        try:
            ok = await asyncio.to_thread(session._send_control_to, source, struct.pack(">BI", 125, rate))
            if ok and session.scrcpy is source:
                self.target = rate
                self.window = None
                session.encoder.update(bitrate=rate, limit_source="network" if rate < self.ceiling else self.original_source)
                log.info("AUTO_RATE viewers=%d target=%d congested=%s", len(clients), rate, bad)
                self.next_tick = now + 1.9
        finally:
            self.busy = False


async def monitor(session):
    while True:
        source = session.scrcpy
        policy = getattr(source, "auto_rate", None)
        if policy is not None and session.running:
            await policy.tick(session, source, time.monotonic())
        await asyncio.sleep(1)
