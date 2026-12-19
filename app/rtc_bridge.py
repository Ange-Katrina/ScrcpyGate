"""One optional WebRTC upstream per scrcpy instance. Signaling stays on the authenticated video socket."""
from __future__ import annotations

import asyncio
import json
import logging
import os
import queue
import secrets
import socket
import subprocess
import threading
from concurrent.futures import Future
from pathlib import Path

from .config import env_str

log = logging.getLogger("webscrcpy.rtc")


class SignalingPipe:
    """Serialize writes and demultiplex replies without blocking the ASGI event loop."""

    def __init__(self, command, *, env=None):
        self.proc = subprocess.Popen(command, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                     stderr=subprocess.DEVNULL, env=env)
        self.events = queue.Queue()
        self._trace = os.getenv("SG_RTC_TRACE_GAPS") == "1"
        self._lock = threading.Lock()
        self._pending: dict[str, Future] = {}
        self._closed = False
        self._reader = threading.Thread(target=self._drain, name="rtc-signaling", daemon=True)
        self._reader.start()

    def _drain(self):
        try:
            for line in self.proc.stdout:
                try:
                    event = json.loads(line)
                except (ValueError, UnicodeError):
                    continue
                if not isinstance(event, dict):
                    continue
                if event.get("type") == "gap":
                    # Keep diagnostics out of the startup handshake and its queue.
                    if self._trace and event.get("stage") in ("source", "hub"):
                        fields = [event.get(k) for k in ("Prev", "RTP", "GapUs", "WriteUs", "PrevWriteUs", "Lost")]
                        if all(type(v) is int for v in fields):
                            log.info("RTC_GAP stage=%s prev=%d rtp=%d gap_us=%d write_us=%d prev_write_us=%d holes=%d",
                                     event["stage"], *fields)
                    continue
                if event.get("id"):
                    with self._lock:
                        waiter = self._pending.pop(event["id"], None)
                    if waiter is not None and waiter.set_running_or_notify_cancel():
                        waiter.set_result(event)
                else:
                    self.events.put(event)
        finally:
            self.events.put({"type": "eof"})
            with self._lock:
                self._closed = True
                pending, self._pending = self._pending, {}
            for waiter in pending.values():
                if waiter.set_running_or_notify_cancel():
                    waiter.set_exception(ConnectionError("RTC helper ended"))

    def expect(self, kind: str, timeout: float) -> dict:
        try:
            event = self.events.get(timeout=timeout)
        except queue.Empty as e:
            raise TimeoutError(f"RTC {kind} timed out") from e
        if event.get("type") != kind:
            raise ConnectionError(f"RTC {kind} unavailable")
        return event

    def send(self, message: dict, waiter: Future | None = None):
        line = json.dumps(message, separators=(",", ":")).encode() + b"\n"
        with self._lock:
            if self._closed:
                raise ConnectionError("RTC helper closed")
            # A cancellation can occur before this executor job runs. If we
            # already own the lock the following close must wait for this send.
            if waiter is not None:
                if waiter.cancelled():
                    return
                self._pending[message["id"]] = waiter
            try:
                self.proc.stdin.write(line)
                self.proc.stdin.flush()
            except (OSError, ValueError):
                if waiter is not None:
                    self._pending.pop(message["id"], None)
                raise

    def discard(self, request_id):
        with self._lock:
            self._pending.pop(request_id, None)

    def stop(self):
        try:
            self.proc.stdin.close()
        except (OSError, ValueError):
            pass
        try:
            self.proc.wait(timeout=2)
        except subprocess.TimeoutExpired:
            self.proc.kill()
            self.proc.wait(timeout=2)
        self._reader.join(timeout=1)
        self.proc.stdout.close()


class RTCBridge:
    @staticmethod
    def configured(target):
        allow = os.environ.get("SG_RTC_TARGET", "").strip()
        return bool(allow and allow != "*" and allow == target
                    and env_str("SCRCPY_SERVER_VERSION", "3.1") == "5.1"
                    and Path(os.environ.get("SG_RTC_BRIDGE") or "bin/sg-bridge").is_file()
                    and Path(os.environ.get("SG_RTC_AGENT") or "bin/sg-android").is_file())

    @classmethod
    def select(cls, adb_path, target, version, mode):
        allow = os.environ.get("SG_RTC_TARGET", "").strip()
        if not allow or allow == "*" or target != allow or version != "5.1" or mode != "raw":
            return None
        host = Path(os.environ.get("SG_RTC_BRIDGE") or "bin/sg-bridge")
        agent = Path(os.environ.get("SG_RTC_AGENT") or "bin/sg-android")
        if not host.is_file() or not agent.is_file():
            log.warning("RTC_HELPER_UNAVAILABLE using standard transport")
            return None
        return cls([adb_path, "-s", target], host.resolve(), agent.resolve())

    def __init__(self, adb, host, agent):
        self.adb, self.host_path, self.agent_path = adb, host, agent
        self.scid = f"{1 + secrets.randbelow(0x7ffffffe):08x}"
        self.remote = "/data/local/tmp/sg-rtc-" + self.scid
        self.jar = self.remote + ".jar"
        self.host: SignalingPipe | None = None
        self.agent: SignalingPipe | None = None
        self.video = None
        self._stopped = threading.Event()

    def prepare(self):
        # Establish UDP before starting the server. A failed ICE check can then
        # use the old ADB path without restarting a running encoder.
        token = secrets.token_hex(24)
        self.host = SignalingPipe([str(self.host_path), "bridge"], env=dict(os.environ, SG_RTC_TOKEN=token))
        ready = self.host.expect("ready", 10)
        self.video = socket.create_connection(("127.0.0.1", ready["port"]), timeout=2)
        self.video.sendall(token.encode() + b"\n")
        self.video.settimeout(None)
        subprocess.run(self.adb + ["push", str(self.agent_path), self.remote], capture_output=True,
                       check=True, timeout=20)
        subprocess.run(self.adb + ["shell", "chmod", "700", self.remote], capture_output=True,
                       check=True, timeout=5)
        self.agent = SignalingPipe(self.adb + ["shell", "-T", self.remote, "device", self.scid])
        self.agent.send({"type": "offer", "sdp": ready["sdp"],
                         "trace": os.getenv("SG_RTC_TRACE_GAPS") == "1"})
        answer = self.agent.expect("answer", 5)
        self.host.send({"type": "upstream_answer", "sdp": answer["sdp"]})
        self.agent.expect("ice", 4)

    def connect_video(self):
        self.agent.expect("connected", 10)
        return self.video

    async def answer(self, peer, sdp):
        if not isinstance(sdp, str) or not 0 < len(sdp) <= 128 * 1024 or self._stopped.is_set():
            raise ValueError("invalid offer")
        waiter = Future()
        msg = {"type": "offer", "id": secrets.token_hex(12), "peer": peer, "sdp": sdp}
        try:
            await asyncio.to_thread(self.host.send, msg, waiter)
            reply = await asyncio.wait_for(asyncio.wrap_future(waiter), timeout=9)
        finally:
            if not waiter.done() or waiter.cancelled():
                waiter.cancel()
                await asyncio.to_thread(self.host.discard, msg["id"])
        answer = reply.get("sdp")
        if reply.get("type") != "answer" or reply.get("peer") != peer or not isinstance(answer, str) or not answer:
            raise ConnectionError("RTC offer rejected")
        return answer

    async def detach(self, peer):
        if self.host is not None and not self._stopped.is_set():
            try:
                await asyncio.to_thread(self.host.send, {"type": "close", "peer": peer})
            except (ValueError, OSError):
                pass

    def stop(self):
        if self._stopped.is_set():
            return
        self._stopped.set()
        if self.video is not None:
            self.video.close()
        for part in (self.agent, self.host):
            if part:
                try:
                    part.stop()
                except (OSError, subprocess.SubprocessError):
                    log.warning("RTC_HELPER_STOP_FAILED")
        try:
            subprocess.run(self.adb + ["shell", "rm", "-f", self.remote, self.jar], capture_output=True,
                           check=True, timeout=5)
        except (OSError, subprocess.SubprocessError):
            log.warning("RTC_TEMP_CLEANUP_FAILED scid=%s", self.scid)
