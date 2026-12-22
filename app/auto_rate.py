"""One shared Android encoder. All decisions run on the session event loop."""
import asyncio
import logging
import secrets
import sqlite3
import struct
import time
from dataclasses import dataclass


log = logging.getLogger("webscrcpy.auto_rate")
MIN_SHARE_BPS = 100_000


@dataclass
class Feedback:
    token: str = ""
    enqueued: float = 0
    dispatching: bool = False
    sent: float | None = None
    baseline: float = float("inf")
    received: float | None = None  # Matching ACKs establish feedback support.
    bad: int = 0
    drops: int = 0
    media_reported: bool = False
    media_at: float | None = None
    media_floor: int | None = None

    def enqueue(self, token, now):
        self.token = token
        self.enqueued = now
        self.dispatching = False
        self.sent = None

    def begin_send(self, token):
        if not self.token or token != self.token or self.dispatching or self.sent is not None:
            return False
        self.dispatching = True
        return True

    def finish_send(self, token, now):
        if token == self.token and self.dispatching:
            self.dispatching = False
            self.sent = now

    def media_congested(self, media):
        # Only accept short, disjoint browser counter intervals. A consistently
        # high relay RTT is normal for some routes. Look for a rising delay
        # together with retransmissions, loss or jitter.
        if not isinstance(media, dict):
            return None
        received, lost = media.get("received"), media.get("lost")
        if not all(type(v) is int and 0 <= v <= 1_000_000 for v in (received, lost)):
            return None
        if received + lost == 0:
            return None
        rtt = media.get("rttMs")
        rising = False
        if type(rtt) is int and 0 < rtt <= 60000:
            self.media_floor = min(self.media_floor or rtt, rtt)
            rising = rtt > self.media_floor + 100
        jitter, nack = media.get("jitterMs"), media.get("nack")
        jittery = type(jitter) is int and 30 <= jitter <= 60000
        retries = type(nack) is int and 3 <= nack <= 100000
        loss = lost / (received + lost)
        return (lost >= 3 and loss > .025 or
                (lost >= 2 and loss >= .01 and (rising or jittery or retries)) or
                (rising and (jittery or retries)))

    def ack(self, msg, now, rtc):
        if (not self.token or msg.get("token") != self.token
                or (self.sent is None and not self.dispatching)):
            return
        self.token = ""
        self.dispatching = False
        self.received = now
        using_media = rtc and "media" in msg
        if using_media != self.media_reported:
            self.bad = 0
            self.baseline = float("inf")
            self.media_reported = using_media
        if using_media:
            congested = self.media_congested(msg["media"])
            if congested is None:
                # A duplicate poll or idle image carries no new evidence.
                if self.media_at is None or now - self.media_at >= 2.5:
                    self.bad = 0
                return
            if self.media_at is None or now - self.media_at >= 2.5:
                self.bad = 0
            self.media_at = now
            self.bad = min(3, self.bad + 1) if congested else 0
            return
        self.media_at = self.media_floor = None
        congested = rtc and msg.get("loss") is True
        # An ACK can race the ASGI send's return. Accept its support/loss
        # evidence, but don't train RTT on local enqueue or send wait time.
        if self.sent is not None:
            rtt = now - self.sent
            self.baseline = min(self.baseline, rtt)
            congested |= rtt > self.baseline + .12 or rtt > .45
        self.bad = min(3, self.bad + 1) if congested else 0


class AutoRate:
    def __init__(self, ceiling, original_source="preset", uplink_mbps=10, *, policy="shared"):
        self.policy = policy
        self.lease_read_failed = False
        self.original_source = original_source
        self.ceiling = self.target = ceiling
        self.budget = round(uplink_mbps * 800_000)  # 20% headroom for overhead and bursts
        self.next_tick = self.recover_at = 0
        self.busy = False
        self._rate_write: asyncio.Task | None = None
        self.samples = {}
        self.total_bytes = 0  # Written by the video reader only.
        self.window = None
        self.measured_bps = None
        self._measurement_used = False
        self._recent_rates = []
        self._last_fanout = 0

    def measure(self, count, now):
        # Measure compressed output independently of the requested rate or
        # viewer churn. Project the same encoder's measured output onto all
        # current viewers. Do not erase the evidence on a successful command.
        total = self.total_bytes
        if self.window is None:
            self.window = now, total
        start, previous = self.window
        if now - start >= 2.9:
            self.measured_bps = (total - previous) * 8 / (now - start)
            self.window = now, total
            self._recent_rates = [*self._recent_rates[-1:], self.measured_bps]
            self._measurement_used = False
        return self.measured_bps is not None and self.measured_bps * count > self.budget * 1.10

    def budget_status(self, count):
        # The share floor can be lower than the ordinary congestion floor
        # (500 kbps), or lower still if the encoder's ceiling is below it.
        minimum = min(MIN_SHARE_BPS, self.ceiling)
        capacity = self.budget // minimum
        return {
            "effective_bps": self.budget,
            "active_viewers": count,
            "minimum_bps": minimum,
            "max_viewers_at_minimum": capacity,
            "insufficient": count > capacity,
        }

    def decide(self, count, congested, healthy, now):
        floor = min(500_000, self.ceiling)
        share = max(MIN_SHARE_BPS, self.budget // max(1, count) // MIN_SHARE_BPS * MIN_SHARE_BPS)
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

    async def tick(self, session, source, now=None):
        # An explicit clock value allows deterministic test ticks. Production
        # uses the same monotonic clock as the video socket's probe/ACK paths.
        def clock():
            return time.monotonic() if now is None else now

        started = clock()
        if self.busy or self._rate_write is not None or started < self.next_tick:
            return
        self.next_tick = started + .95
        self.busy = True
        try:
            await self._tick(session, source, clock)
        finally:
            self.busy = False

    async def _tick(self, session, source, clock):
        owner = None
        if self.policy == "controller_first":
            with session._clients_lock:
                multi = sum(not c.terminated for c in session.clients.values()) > 1
            if multi:
                from . import storage
                from .mirror_runtime import control_lock_epoch
                epoch = control_lock_epoch(session.device_id)
                try:
                    owner = await asyncio.to_thread(storage.active_control_owner, session.device_id)
                    self.lease_read_failed = False
                except (sqlite3.Error, OSError):
                    # Lookup failure is not evidence of congestion or a reason to
                    # terminate a viewer. Use the ordinary shared rules this tick.
                    if not self.lease_read_failed:
                        log.warning("AUTO_RATE controller lookup unavailable; using shared feedback")
                    self.lease_read_failed = True
                if session.scrcpy is not source:
                    return
                if control_lock_epoch(session.device_id) != epoch:
                    owner = None
        # Snapshot and timestamp AFTER the lease read. The bytes and
        # feedback freshness must describe the instant we actually sampled.
        now = clock()
        with session._clients_lock:
            clients = [c for c in session.clients.values() if not c.terminated]
        if not clients:
            self.samples.clear()
            self.window = self.measured_bps = None
            self._recent_rates.clear()
            self._last_fanout = 0
            self._measurement_used = False
            return
        active = {c.id for c in clients}
        self.samples = {k: v for k, v in self.samples.items() if k in active}
        # Never infer from a username, grid tile or client-provided role flag.
        # Only prioritize an unambiguous bound viewer with proven probe support.
        controller = None
        if owner:
            name, lock_id = owner
            matches = [c.id for c in clients
                       if not c.grid_view and c.username == name and lock_id in c.control_lease_ids()]
            if len(matches) == 1:
                sample = self.samples.get(matches[0])
                if sample and sample.received is not None:
                    controller = matches[0]
        count = len(clients)
        if self._last_fanout and count < self._last_fanout:
            # Re-evaluate the measured stream at the smaller fanout immediately.
            self.recover_at = min(self.recover_at, now + 2)
        self._last_fanout = count
        over_budget = self.measure(count, now)
        # Reproject the last completed sample on the current fanout each tick.
        # It can block recovery for longer than it can justify a downshift.
        measured_cut = over_budget and not self._measurement_used
        bad = measured_cut
        known_feedback = healthy_feedback = False
        timed_out = 0
        weak_media = healthy_media = 0
        for c in clients:
            sample = self.samples.setdefault(c.id, Feedback(drops=c.drops))
            sent_age = now - sample.sent if sample.token and sample.sent is not None else 0
            supports_feedback = sample.received is not None
            fresh = supports_feedback and now - sample.received < 2.5
            # A healthy WAF probe says nothing about UDP. With a media-aware
            # viewer, missing or idle windows are neither losses nor headroom.
            using_media = c.rtc_active and sample.media_reported
            media_fresh = using_media and sample.media_at is not None and now - sample.media_at < 2.5
            missed = supports_feedback and sent_age > 1.5 and not using_media
            queued = c.drops > sample.drops or c.queue.full()
            # Keep server-side drops/queue pressure and the fanout budget global.
            # Controller-first scopes only network feedback, not these safeguards.
            bad |= queued
            if controller is None or c.id == controller:
                if media_fresh:
                    weak_media += sample.bad >= 2
                    healthy_media += sample.bad == 0
                elif not using_media:
                    bad |= fresh and sample.bad >= 2
                known_feedback |= supports_feedback
                trusted = media_fresh if using_media else fresh
                healthy_feedback |= trusted and not missed and not sample.bad and not queued
                timed_out += missed
            sample.drops = c.drops
            # Only dispatched probes can time out as network evidence.
            # Replace a stale unsent ticket only if nothing remains queued.
            stale = sent_age > 3 or (
                sample.sent is None and not sample.dispatching and now - sample.enqueued > 3
            )
            if (not sample.token or stale) and c.queue.empty():
                token = secrets.token_hex(8)
                if c.push_notice({"type": "rate_probe", "token": token}):
                    sample.enqueue(token, now)
        # A viewer that never acknowledged may be using older software.
        # A single proven timeout is also inconclusive when another path is
        # independently healthy, but a lone viewer or shared timeouts count.
        # One distant spectator cannot drive the common encoder down while
        # two other current media paths are healthy. Hold recovery meanwhile.
        bad |= weak_media >= 2 or (weak_media == 1 and healthy_media < 2)
        bad |= timed_out > 1 or (timed_out == 1 and not healthy_feedback)
        # Recover after at least one completed byte sample, even for legacy
        # viewers. Absence of a measurement is not evidence of headroom.
        healthy = self.measured_bps is not None and not over_budget and (healthy_feedback or not known_feedback)
        # A single quiet scene must not undo a reduction. Require headroom
        # for the next step across two complete output measurements.
        if weak_media:
            healthy = False
        if healthy and self._recent_rates:
            projected = max(self._recent_rates) * count
            healthy = projected <= self.budget * 0.85 and (
                len(self._recent_rates) == 2 or projected <= self.budget * 0.5
            )
        rate = self.decide(count, bad, healthy, now)
        if rate == self.target:
            # At the floor a window cannot justify more cuts or keep restarting cooldown.
            self._measurement_used |= measured_cut
            return
        self._rate_write = asyncio.create_task(
            self._write_and_commit(session, source, rate, len(clients), bad, controller is not None, clock,
                                   measured_cut=measured_cut)
        )
        # Cancelling the wait cannot un-send a threaded socket write. Own its
        # state update alongside that write, not in the cancelling caller.
        await asyncio.shield(self._rate_write)

    async def _write_and_commit(self, session, source, rate, count, congested, controller_first, clock, *, measured_cut):
        try:
            ok = await asyncio.to_thread(session._send_control_to, source, struct.pack(">BI", 125, rate))
            if ok and session.scrcpy is source and session.running:
                # The same shielded write commits both the encoder state and
                # the consumed sample. A failed write leaves evidence retryable.
                self._measurement_used |= measured_cut
                self.target = rate
                session.encoder.update(bitrate=rate, limit_source="network" if rate < self.ceiling else self.original_source)
                log.info("AUTO_RATE viewers=%d target=%d congested=%s feedback=%s",
                         count, rate, congested, "controller" if controller_first else "shared")
                self.next_tick = clock() + 1.9
        except Exception:
            log.exception("AUTO_RATE control write failed device=%s", session.device_id)
        finally:
            self._rate_write = None


async def monitor(session, source):
    try:
        while session.running and session.scrcpy is source:
            await source.auto_rate.tick(session, source)
            await asyncio.sleep(1)
    except Exception:
        log.exception("AUTO_RATE monitor stopped device=%s", session.device_id)
