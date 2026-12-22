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
from concurrent.futures import Future, ThreadPoolExecutor
from pathlib import Path

from . import runtime_settings as rt

log = logging.getLogger("webscrcpy.rtc")


class SignalingPipe:
    """Serialize writes and demultiplex replies without blocking the ASGI event loop."""

    def __init__(self, command):
        # Only the API process issues TURN credentials. Helpers never need the master key.
        env = {k: v for k, v in os.environ.items() if k not in ("SG_TURN_KEY_ID", "SG_TURN_KEY_API_TOKEN")}
        self.proc = subprocess.Popen(command, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                     stderr=subprocess.DEVNULL, env=env)
        self.events = queue.Queue()
        self._trace = os.getenv("SG_RTC_TRACE_GAPS") == "1"
        self._lock = threading.Lock()
        self._pending: dict[str, Future] = {}
        self._sync_handlers = {}
        self.users = 0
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
                if event.get("type") == "sync":
                    stream = event.get("stream")
                    if not isinstance(stream, str):
                        continue
                    with self._lock:
                        handler = self._sync_handlers.get(stream)
                    if handler is not None:
                        loop, callback = handler
                        try:
                            loop.call_soon_threadsafe(callback)
                        except RuntimeError:
                            if not loop.is_closed():
                                raise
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


class GatewayStream:
    """One capture lease on the process-wide gateway, with independent signaling and media."""

    _lock = threading.Lock()
    _current = None

    def __init__(self, path, token):
        self.stream = secrets.token_hex(16)
        self.request = secrets.token_hex(12)
        self.ready = Future()
        self._released = False
        with self._lock:
            gateway = type(self)._current
            if gateway is None or gateway.proc.poll() is not None:
                gateway = SignalingPipe([str(path), "gateway"])
                try:
                    listening = gateway.expect("listening", 5)
                    if listening.get("port") != rt.rtc_udp_port():
                        raise ConnectionError("unexpected gateway UDP port")
                except BaseException:
                    gateway.stop()
                    raise
                type(self)._current = gateway
                log.info("RTC_GATEWAY_READY udp_port=%s", listening["port"])
            gateway.users += 1
            self.gateway = gateway
        try:
            self.send({"type": "start", "id": self.request, "token": token,
                       "lan": rt.rtc_addresses()["lan"]}, self.ready)
        except BaseException:
            self.stop()
            raise

    def expect(self, kind, timeout):
        reply = self.ready.result(timeout=timeout)
        if reply.get("type") != kind:
            raise ConnectionError("RTC stream unavailable")
        return reply

    def send(self, message, waiter=None):
        if self._released:
            raise ConnectionError("RTC stream closed")
        self.gateway.send({**message, "stream": self.stream}, waiter)

    def discard(self, request_id):
        self.gateway.discard(request_id)

    def on_sync(self, loop, callback):
        with self.gateway._lock:
            if not self._released:
                self.gateway._sync_handlers[self.stream] = (loop, callback)

    def stop(self):
        with self._lock:
            if self._released:
                return
            self._released = True
            with self.gateway._lock:
                self.gateway._sync_handlers.pop(self.stream, None)
            self.discard(self.request)
            try:
                self.gateway.send({"type": "stop", "stream": self.stream})
            except (OSError, ValueError):
                pass
            self.gateway.users -= 1
            if self.gateway.users == 0:
                if type(self)._current is self.gateway:
                    type(self)._current = None
                # Wait for port release before a new capture can launch its gateway.
                self.gateway.stop()


class RTCSetupError(ConnectionError):
    def __init__(self, stage):
        self.stage = stage
        super().__init__(f"RTC setup failed at {stage}")


class RTCBridge:
    @staticmethod
    def device_enabled(target, override=None):
        # Preserve the device preference while the master switch is off. Only
        # the original deployment opt-in can enable a target by inheritance.
        allow = rt.environment_value("SG_RTC_TARGET")
        if not target or target == "*" or (allow and target != allow):
            return False
        if override is not None:
            return override is True
        return bool(allow and rt.environment_value("SCRCPY_SERVER_VERSION") == "5.1")

    @classmethod
    def allowed(cls, target, override=None):
        return rt.webrtc_enabled() and cls.device_enabled(target, override)

    @staticmethod
    def _helper_paths():
        arm = os.environ.get("SG_RTC_AGENT") or "bin/sg-android"
        return (Path(os.environ.get("SG_RTC_BRIDGE") or "bin/sg-bridge"),
                Path(arm), Path(os.environ.get("SG_RTC_AGENT_AMD64") or arm + "-amd64"))

    @classmethod
    def helpers_available(cls):
        host, *agents = cls._helper_paths()
        return host.is_file() and any(path.is_file() for path in agents)

    @classmethod
    def configured(cls, target, override=None):
        return cls.allowed(target, override) and cls.helpers_available()

    @classmethod
    def select(cls, adb_path, target, version, mode, *, override=None):
        if version != "5.1" or mode != "raw" or not cls.allowed(target, override):
            return None
        host, arm, amd = cls._helper_paths()
        if not host.is_file() or not (arm.is_file() or amd.is_file()):
            log.warning("RTC_HELPER_UNAVAILABLE using standard transport")
            return None
        return cls([adb_path, "-s", target], host.resolve(), arm.resolve(), amd.resolve())

    def __init__(self, adb, host, agent, amd64_agent=None):
        self.adb, self.host_path = adb, host
        self.agents = {"arm64-v8a": agent, "x86_64": amd64_agent}
        self.scid = f"{1 + secrets.randbelow(0x7ffffffe):08x}"
        self.remote = "/data/local/tmp/sg-rtc-" + self.scid
        self.jar = self.remote + ".jar"
        self.host: GatewayStream | None = None
        self.agent: SignalingPipe | None = None
        self.video = None
        self._stopped = threading.Event()

    @staticmethod
    def _stage(stage, action, *args, **kwargs):
        try:
            return action(*args, **kwargs)
        except (OSError, ValueError, KeyError, subprocess.SubprocessError) as exc:
            raise RTCSetupError(stage) from exc

    def _install_agent(self):
        # Query the target once per upstream, in parallel with ICE gathering.
        result = self._stage("agent_abi", subprocess.run,
                             self.adb + ["shell", "getprop", "ro.product.cpu.abi"],
                             capture_output=True, check=True, timeout=3)
        abi = result.stdout.decode("ascii", errors="replace").strip()
        if abi not in self.agents:
            raise RTCSetupError("agent_abi_unsupported")
        agent = self.agents[abi]
        if not agent or not Path(agent).is_file():
            raise RTCSetupError("agent_binary_missing")
        self._stage("agent_push", subprocess.run, self.adb + ["push", str(agent), self.remote],
                    capture_output=True, check=True, timeout=20)
        self._stage("agent_permissions", subprocess.run, self.adb + ["shell", "chmod", "700", self.remote],
                    capture_output=True, check=True, timeout=5)

    def _open_mirror(self, port, token):
        self.video = socket.create_connection(("127.0.0.1", port), timeout=2)
        self.video.sendall(token.encode() + b"\n")
        self.video.settimeout(None)

    def prepare(self):
        # The local bridge gathering ICE and copying the device agent use
        # independent transports. Join both before launch or caller cleanup.
        with ThreadPoolExecutor(max_workers=1, thread_name_prefix="rtc-agent-install") as worker:
            install = worker.submit(self._install_agent)
            direct = os.getenv("SG_RTC_ICE_JSON", "").strip() in ("", "[]")
            try:
                self._negotiate(install, 1.5 if direct else 4)
            except RTCSetupError as exc:
                if (not direct or exc.stage != "upstream_ice" or
                        not isinstance(exc.__cause__, TimeoutError) or self._stopped.is_set()):
                    raise
                # Reuse the uploaded helper and create fresh peers and ICE
                # credentials on the same port. Both waits still total 4 s.
                log.warning("RTC_ICE_RETRY stage=upstream_ice")
                self._close_peers()
                if self._stopped.is_set():
                    raise RTCSetupError("cancelled") from exc
                self._negotiate(None, 2.5)

    def _negotiate(self, install, ice_timeout):
        token = secrets.token_hex(24)
        self.host = self._stage("bridge_launch", GatewayStream, self.host_path, token)
        ready = self._stage("bridge_offer", self.host.expect, "ready", 10)
        sdp = ready.get("sdp")
        if type(ready.get("port")) is not int or not 0 < ready["port"] <= 65535 or not isinstance(sdp, str) or not sdp:
            raise RTCSetupError("bridge_offer")
        self._stage("bridge_mirror", self._open_mirror, ready["port"], token)
        if install is not None:
            install.result()
        self.agent = self._stage("agent_launch", SignalingPipe,
                                 self.adb + ["shell", "-T", self.remote, "device", self.scid])
        self._stage("agent_offer", self.agent.send, {"type": "offer", "sdp": sdp,
                    "trace": os.getenv("SG_RTC_TRACE_GAPS") == "1"})
        answer = self._stage("agent_answer", self.agent.expect, "answer", 5)
        sdp = answer.get("sdp")
        if not isinstance(sdp, str) or not sdp:
            raise RTCSetupError("agent_answer")
        self._stage("upstream_answer", self.host.send, {"type": "upstream_answer", "sdp": sdp})
        self._stage("upstream_ice", self.agent.expect, "ice", ice_timeout)

    def connect_video(self):
        self.agent.expect("connected", 10)
        return self.video

    async def answer(self, peer, sdp, *, turn=None, restart=False):
        if not isinstance(sdp, str) or not 0 < len(sdp) <= 128 * 1024 or self._stopped.is_set():
            raise ValueError("invalid offer")
        waiter = Future()
        route = {"turn": turn} if turn else rt.rtc_addresses()
        msg = {"type": "restart" if restart else "offer", "id": secrets.token_hex(12),
               "peer": peer, "sdp": sdp, **route}
        host = self.host
        if host is None:
            raise ConnectionError("RTC stream closed")
        try:
            # Leave time for ICE/DTLS and the first IDR inside the browser deadline.
            async with asyncio.timeout(9 if turn else 3):
                await asyncio.to_thread(host.send, msg, waiter)
                reply = await asyncio.wrap_future(waiter)
        finally:
            if not waiter.done() or waiter.cancelled():
                waiter.cancel()
                await asyncio.to_thread(host.discard, msg["id"])
        answer = reply.get("sdp")
        if reply.get("type") != "answer" or reply.get("peer") != peer or not isinstance(answer, str) or not answer:
            raise ConnectionError("RTC offer rejected")
        return answer

    async def detach(self, peer):
        host = self.host
        if host is not None and not self._stopped.is_set():
            try:
                await asyncio.to_thread(host.send, {"type": "close", "peer": peer})
            except (ValueError, OSError):
                pass

    def stop(self):
        if self._stopped.is_set():
            return
        self._stopped.set()
        self._close_peers()
        try:
            subprocess.run(self.adb + ["shell", "rm", "-f", self.remote, self.jar], capture_output=True,
                           check=True, timeout=5)
        except (OSError, subprocess.SubprocessError):
            log.warning("RTC_TEMP_CLEANUP_FAILED scid=%s", self.scid)

    def _close_peers(self):
        if self.video is not None:
            self.video.close()
        for part in (self.agent, self.host):
            if part:
                try:
                    part.stop()
                except (OSError, subprocess.SubprocessError):
                    log.warning("RTC_HELPER_STOP_FAILED")
        self.agent = self.host = self.video = None
