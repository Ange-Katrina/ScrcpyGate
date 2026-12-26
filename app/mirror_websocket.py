"""Video and control WebSocket implementation for the mirror runtime."""

from __future__ import annotations

import asyncio
import base64
import inspect
import json
import logging
import math
import time
import uuid
from dataclasses import dataclass
from typing import Any

from fastapi import WebSocket
from starlette.websockets import WebSocketDisconnect

from . import i18n, rtc_turn, storage
from .rtc_bridge import RTCBridge
from .booleans import InvalidBooleanValue, parse_bool_strict
from .mirror_manager import exposed_snapshot, manager
from . import runtime_settings as rt
from .mirror_runtime import (
    CONTROL_LEASE_VERIFY_INTERVAL,
    CONTROL_PERMISSION_RECHECK_INTERVAL,
    MAX_VIDEO_CONNECTIONS_PER_USER,
    SCRCPY_ALLOWED_CLIENT_CONTROL_TYPES,
    SCRCPY_CLIENT_CLIPBOARD_MAX_BYTES,
    SCRCPY_CLIENT_CONTROL_MAX_BASE64_CHARS,
    SCRCPY_CLIENT_CONTROL_MAX_BYTES,
    SCRCPY_CLIENT_TEXT_MAX_BYTES,
    VIDEO_PERMISSION_RECHECK_SECONDS,
    VIDEO_SEND_TIMEOUT_SECONDS,
    ClientSession,
    ControlAuditCallback,
    StreamNotice,
    StreamReset,
    StreamTermination,
    acquire_control_lock,
    control_lock_epoch,
    release_control_lock,
    renew_control_lock,
)
from .devices import public_lock_payload
from .mirror_record import record_registry
from .runtime import connection_policy, disconnect_stop_delay_seconds
from .viewer_policy import ViewerActivity

log = logging.getLogger("webscrcpy.mirror")

_video_connection_counts: dict[str, int] = {}


def _reserve_video_connection(username: str) -> bool:
    """Claim one video slot without awaiting, so handshakes cannot race.

    The check and the increment happen in the same synchronous step; every
    ``await`` of a handshake therefore happens after the slot is already owned.
    """
    current = _video_connection_counts.get(username, 0)
    if current >= rt.get("MAX_VIDEO_CONNECTIONS_PER_USER", MAX_VIDEO_CONNECTIONS_PER_USER):
        return False
    _video_connection_counts[username] = current + 1
    return True


def _release_video_connection(username: str) -> None:
    remaining = _video_connection_counts.get(username, 0) - 1
    if remaining > 0:
        _video_connection_counts[username] = remaining
    else:
        _video_connection_counts.pop(username, None)


async def _run_session_check(session_check) -> bool:
    if session_check is None:
        return True
    try:
        result = session_check()
        if inspect.isawaitable(result):
            result = await result
        return bool(result)
    except asyncio.CancelledError:
        raise
    except Exception:
        log.exception("WEBSOCKET_SESSION_CHECK_FAILED")
        return False


def _u16(data: bytes, offset: int) -> int:
    return int.from_bytes(data[offset:offset + 2], "big", signed=False)


def _u32(data: bytes, offset: int) -> int:
    return int.from_bytes(data[offset:offset + 4], "big", signed=False)


def _validate_keycode_payload(payload: bytes) -> tuple[bool, str]:
    # inject keycode: type + action + keycode + repeat + meta
    if len(payload) != 14:
        return False, "invalid_length"
    if payload[1] not in (0, 1):
        return False, "invalid_action"
    return True, ""


def _validate_text_payload(payload: bytes) -> tuple[bool, str]:
    # inject text: type + u32 length + UTF-8 bytes
    if len(payload) < 5:
        return False, "invalid_length"
    text_length = _u32(payload, 1)
    if text_length > SCRCPY_CLIENT_TEXT_MAX_BYTES:
        return False, "text_too_large"
    if len(payload) != 5 + text_length:
        return False, "invalid_length"
    try:
        payload[5:].decode("utf-8")
    except UnicodeDecodeError:
        return False, "invalid_text"
    return True, ""


def _validate_touch_payload(payload: bytes) -> tuple[bool, str]:
    # inject touch: scrcpy 5.1 message layout
    if len(payload) != 32:
        return False, "invalid_length"
    if payload[1] not in (0, 1, 2):
        return False, "invalid_action"
    if _u16(payload, 18) == 0 or _u16(payload, 20) == 0:
        return False, "invalid_position"
    return True, ""


def _validate_scroll_payload(payload: bytes) -> tuple[bool, str]:
    # inject scroll: browser deltas are scaled before forwarding to scrcpy 5.1
    if len(payload) != 21:
        return False, "invalid_length"
    if _u16(payload, 9) == 0 or _u16(payload, 11) == 0:
        return False, "invalid_position"
    return True, ""


def _validate_action_payload(payload: bytes) -> tuple[bool, str]:
    # Back/wake action or display power: type + one byte in {0, 1}.
    if len(payload) != 2:
        return False, "invalid_length"
    if payload[1] not in (0, 1):
        return False, "invalid_action"
    return True, ""


def _validate_set_clipboard_payload(payload: bytes) -> tuple[bool, str]:
    # set clipboard: type + u64 sequence + paste flag + u32 length + UTF-8 text.
    # The text carrier for CJK and emoji: the device-side inject-text message
    # cannot resolve them through its key character map.
    if len(payload) < 14:
        return False, "invalid_length"
    if payload[9] not in (0, 1):
        return False, "invalid_paste_flag"
    text_length = _u32(payload, 10)
    if text_length > SCRCPY_CLIENT_CLIPBOARD_MAX_BYTES:
        return False, "text_too_large"
    if len(payload) != 14 + text_length:
        return False, "invalid_length"
    try:
        payload[14:].decode("utf-8")
    except UnicodeDecodeError:
        return False, "invalid_text"
    return True, ""


def _validate_panel_payload(payload: bytes) -> tuple[bool, str]:
    # scrcpy expand notifications, expand settings and collapse panels have no body.
    return (True, "") if len(payload) == 1 else (False, "invalid_length")


_CONTROL_PAYLOAD_VALIDATORS = {
    0: _validate_keycode_payload,
    1: _validate_text_payload,
    2: _validate_touch_payload,
    3: _validate_scroll_payload,
    4: _validate_action_payload,
    5: _validate_panel_payload,
    6: _validate_panel_payload,
    7: _validate_panel_payload,
    9: _validate_set_clipboard_payload,
    10: _validate_action_payload,
}


def validate_client_control_payload(payload: bytes) -> tuple[bool, str]:
    """Allow only the scrcpy control messages generated by ScrcpyInput."""
    if not payload:
        return False, "empty"
    if len(payload) > SCRCPY_CLIENT_CONTROL_MAX_BYTES:
        return False, "too_large"
    msg_type = payload[0]
    if msg_type not in SCRCPY_ALLOWED_CLIENT_CONTROL_TYPES:
        return False, "unsupported_type"
    validator = _CONTROL_PAYLOAD_VALIDATORS.get(msg_type)
    return validator(payload) if validator else (False, "unsupported_type")


@dataclass
class ControlLeaseState:
    """Short-lived verification state for a control WebSocket connection."""

    verified_until: float = 0.0
    epoch: int = -1
    permission_verified_until: float = 0.0
    viewer_id: str = ""
    last_input: float | None = None

    def mark_verified(self, epoch: int) -> None:
        self.epoch = epoch
        self.verified_until = time.monotonic() + CONTROL_LEASE_VERIFY_INTERVAL

    def clear(self) -> None:
        self.last_input = None
        self.epoch = -1
        self.verified_until = 0.0

    def mark_permission_verified(self) -> None:
        self.permission_verified_until = time.monotonic() + CONTROL_PERMISSION_RECHECK_INTERVAL

    def permission_is_verified(self) -> bool:
        return time.monotonic() < self.permission_verified_until

    def is_verified(self, epoch: int) -> bool:
        return self.epoch == epoch and time.monotonic() < self.verified_until


async def _emit_control_audit(
    callback: ControlAuditCallback | None,
    action: str,
    **fields: Any,
) -> None:
    if callback is None:
        return
    try:
        await callback(action, **fields)
    except asyncio.CancelledError:
        raise
    except Exception:
        log.exception("CONTROL_AUDIT_CALLBACK_FAILED action=%s", action)


@dataclass
class _VideoStreamState:
    """Reason shared by the concurrent video sender/receiver tasks."""

    end_reason: str = "disconnect"
    bridge: RTCBridge | None = None
    negotiation: asyncio.Task | None = None
    offered: bool = False
    restarted: bool = False
    answered: bool = False
    connected: bool = False
    next_refresh: float = 0.0
    epoch: int | None = None
    turn_requested: bool = False
    turn_server: dict | None = None

    def bind_rtc(self, client, session, payload):
        # A new viewer can join an older shared capture after WebRTC was disabled.
        # Leave existing peers alone and serve this viewer the regular video stream.
        if not rt.webrtc_enabled():
            return False
        bridge = getattr(getattr(session, "scrcpy", None), "rtc", None)
        if self.bridge is not None or client.terminated or not client.rtc_requested or not isinstance(bridge, RTCBridge):
            return False
        generation = session._current_video_generation()
        if payload.get("rtc_epoch", generation) != generation:
            return False
        self.bridge = bridge
        self.epoch = generation
        self.restarted = self.connected = self.answered = self.offered = False
        self.next_refresh = 0.0
        payload.update(rtc=True, rtc_epoch=generation)
        return True

    async def release_rtc(self, client, *, resume_session=None):
        was_active, client.rtc_active = client.rtc_active, False
        bridge, self.bridge = self.bridge, None
        epoch, self.epoch = self.epoch, None
        self.turn_requested = False
        self.turn_server = None
        self.answered = False
        task, self.negotiation = self.negotiation, None
        sent, self.offered = self.offered, False
        try:
            # The browser has already abandoned this peer. Queue its Raw v2
            # keyframe before waiting for signaling cleanup, but never prime
            # a replacement generation or bypass the regular WS data path.
            if (was_active and resume_session is not None and not client.terminated
                    and resume_session.running and epoch == resume_session._current_video_generation()
                    and bridge is getattr(resume_session.scrcpy, "rtc", None)):
                resume_session.prime_client(client, reason="rtc_fallback")
            if task is not None and task is not asyncio.current_task():
                task.cancel()
                await asyncio.gather(task, return_exceptions=True)
        finally:
            if bridge is not None and sent:
                await asyncio.shield(bridge.detach(client.id))

    def _rtc_current(self, client, session, bridge, epoch):
        return (bridge is not None and self.bridge is bridge and self.epoch == epoch and not client.terminated
                and bridge is getattr(getattr(session, "scrcpy", None), "rtc", None)
                and epoch == session._current_video_generation())

    async def allocate_turn(self, client, session):
        bridge, epoch = self.bridge, self.epoch
        try:
            failure_reason = "turn_unavailable"
            if not rt.webrtc_enabled() or not rtc_turn.available(client.websocket):
                raise ValueError("TURN unavailable")
            failure_reason = "turn_credentials"
            browser, gateway = await rtc_turn.issue_pair()
        except (OSError, ValueError):
            if self._rtc_current(client, session, bridge, epoch):
                if not client.queue.full():
                    client.push_notice({"type": "rtc_fallback", "rtc_epoch": epoch, "reason": failure_reason})
                await self.release_rtc(client)
            return
        if not self._rtc_current(client, session, bridge, epoch):
            return
        self.turn_server = gateway
        if client.queue.full() or not client.push_notice({"type": "rtc_turn", "rtc_epoch": epoch, "iceServers": [browser]}):
            await self.release_rtc(client)

    async def negotiate(self, client, session, sdp, *, restart=False):
        bridge, epoch = self.bridge, self.epoch
        failure_reason = None
        try:
            if self.turn_requested:
                failure_reason = "turn_browser_relay"
                if not self.turn_server or not rtc_turn.relay_only(sdp):
                    raise ValueError("missing TURN relay")
                server, self.turn_server = self.turn_server, None
                failure_reason = "turn_gateway_relay"
                answer = await bridge.answer(client.id, sdp, turn=server)
                if not rtc_turn.relay_only(answer):
                    raise ValueError("gateway has no TURN relay")
            elif restart:
                answer = await bridge.answer(client.id, sdp, restart=True)
            else:
                answer = await bridge.answer(client.id, sdp)
        except (OSError, ValueError):
            if self._rtc_current(client, session, bridge, epoch):
                failure = {"type": "rtc_fallback", "rtc_epoch": epoch}
                if failure_reason:
                    failure["reason"] = failure_reason
                if not client.queue.full():
                    client.push_notice(failure)
                await self.release_rtc(client, resume_session=session)
            return
        if not self._rtc_current(client, session, bridge, epoch):
            return
        payload = {"type": "rtc_answer", "rtc_epoch": self.epoch, "sdp": answer}
        if restart:
            payload["restart"] = True
        self.answered = client.push_notice(payload)
        if not self.answered:
            await self.release_rtc(client, resume_session=session)

    async def signal(self, msg, client, session):
        if self.bridge is None or client.terminated or msg.get("rtc_epoch") != self.epoch:
            return
        if getattr(session.scrcpy, "rtc", None) is not self.bridge:
            await self.release_rtc(client)
            return
        kind = msg["type"]
        if kind == "rtc_turn" and not self.turn_requested and not self.offered:
            self.turn_requested = True
            self.negotiation = asyncio.create_task(self.allocate_turn(client, session))
        elif kind == "rtc_offer" and msg.get("restart") is True:
            if (self.restarted or not self.answered or not client.rtc_active or self.turn_requested
                    or not self._rtc_current(client, session, self.bridge, self.epoch)):
                return
            self.restarted = True
            self.negotiation = asyncio.create_task(self.negotiate(client, session, msg.get("sdp"), restart=True))
        elif kind == "rtc_offer" and not self.offered:
            if self.turn_requested and not self.turn_server:
                return
            self.offered = True
            self.negotiation = asyncio.create_task(self.negotiate(client, session, msg.get("sdp")))
        elif kind in ("rtc_connected", "rtc_refresh") and self.answered:
            if self.epoch != session._current_video_generation():
                return
            if kind == "rtc_connected" and not self.connected and not client.rtc_active:
                self.connected = True
                session.request_sync_frame()
            elif kind == "rtc_refresh" and client.rtc_active:
                now = time.monotonic()
                if now >= self.next_refresh:
                    self.next_refresh = now + 2.0
                    session.request_sync_frame(stalled=True)
        elif kind == "rtc_playing" and self.answered and not client.rtc_active:
            client.rtc_active = True
            client.clear_queue()
        elif kind == "rtc_fallback":
            await self.release_rtc(client, resume_session=session)


def _upstream_fallback(session, client: ClientSession) -> str | None:
    source = getattr(session, "scrcpy", None)
    if (not client.rtc_requested or not rt.webrtc_enabled() or not getattr(session, "running", False)
            or getattr(session, "effective_stream_mode", None) == "legacy"
            or getattr(source, "video_socket", None) is None or getattr(source, "rtc", None) is not None):
        return None
    reason = getattr(source, "rtc_fallback_reason", None)
    if reason in ("upstream_ice_timeout", "upstream_ice", "upstream_prepare", "upstream_video"):
        return reason
    return None


def _video_hello_payload(session, client: ClientSession, public_id: str) -> dict:
    legacy = session.effective_stream_mode == "legacy"
    scrcpy = getattr(session, "scrcpy", None)
    # Expose only the transport class of the currently opened video source.
    # Never expose the device address or infer it from the browser's protocol.
    upstream = None
    if getattr(session, "running", False) and getattr(scrcpy, "video_socket", None) is not None:
        upstream = "webrtc-helper" if isinstance(getattr(scrcpy, "rtc", None), RTCBridge) else "adb-forward"
    fallback = _upstream_fallback(session, client)
    return {
        "type": "hello",
        **({"rtc_fallback_reason": fallback} if fallback else {}),
        "client_id": client.id,
        "device_id": public_id,
        "video_transport": "legacy-annexb" if legacy else "raw-v2",
        "video_packet_unit": "nal" if legacy else "access_unit",
        "video_codec": "h264",
        "video_upstream": upstream,
        "video_protocol_version": 0 if legacy else 1,
        "session": exposed_snapshot(session, public_id),
    }


async def _video_sender(
    websocket: WebSocket,
    client: ClientSession,
    device_id: str,
    user: dict,
    state: _VideoStreamState,
    session=None,
) -> None:
    try:
        while True:
            frame = await client.get_frame()
            if frame is None:
                state.end_reason = "stream_ended"
                await asyncio.wait_for(
                    websocket.close(code=1011, reason="video stream ended"),
                    timeout=rt.get("VIDEO_SEND_TIMEOUT_SECONDS", VIDEO_SEND_TIMEOUT_SECONDS),
                )
                return
            if isinstance(frame, StreamReset):
                await state.release_rtc(client)
                payload = {"type": "stream_reset", "generation": frame.generation}
                if frame.video is not None:
                    payload["video"] = frame.video
                await asyncio.wait_for(websocket.send_json(payload), timeout=rt.get("VIDEO_SEND_TIMEOUT_SECONDS", VIDEO_SEND_TIMEOUT_SECONDS))
                continue
            if isinstance(frame, StreamNotice):
                kind = frame.payload.get("type")
                if kind == "video_cadence" and (session is None or
                        frame.payload.pop("epoch", None) != session._current_video_generation()):
                    continue
                if kind == "rtc_turn" and (
                    not state.turn_requested or state.epoch != frame.payload.get("rtc_epoch")
                    or session is None or state.epoch != session._current_video_generation()
                ):
                    continue
                if kind == "rtc_upstream_fallback":
                    # A queued notice may outlive the capture it describes.
                    if session is None or frame.payload.get("rtc_epoch") != session._current_video_generation():
                        continue
                    reason = _upstream_fallback(session, client)
                    if not reason:
                        continue
                    frame.payload["rtc_fallback_reason"] = reason
                if kind == "rtc_ready" and not state.bind_rtc(client, session, frame.payload):
                    continue
                timeout = rt.get("VIDEO_SEND_TIMEOUT_SECONDS", VIDEO_SEND_TIMEOUT_SECONDS)
                if kind == "rate_probe":
                    rate = getattr(getattr(session, "scrcpy", None), "auto_rate", None)
                    sample = rate.samples.get(client.id) if rate is not None else None
                    token = frame.payload["token"]
                    if sample is None or not sample.begin_send(token):
                        continue  # queued on a superseded transport
                    await asyncio.wait_for(websocket.send_json(frame.payload), timeout=timeout)
                    sample.finish_send(token, time.monotonic())
                else:
                    # 控制面通知（投屏记录邀请/上传请求/参与者状态/汇总回传）。
                    await asyncio.wait_for(websocket.send_json(frame.payload), timeout=timeout)
                continue
            if isinstance(frame, StreamTermination):
                state.end_reason = "session_limit" if frame.reason == "session_limit" else "stream_terminated"
                await asyncio.wait_for(
                    websocket.close(code=frame.code, reason=frame.reason),
                    timeout=rt.get("VIDEO_SEND_TIMEOUT_SECONDS", VIDEO_SEND_TIMEOUT_SECONDS),
                )
                return
            await asyncio.wait_for(websocket.send_bytes(frame), timeout=rt.get("VIDEO_SEND_TIMEOUT_SECONDS", VIDEO_SEND_TIMEOUT_SECONDS))
    except (WebSocketDisconnect, asyncio.CancelledError):
        raise
    except Exception as exc:
        state.end_reason = "error"
        log.warning(
            "VIDEO_CLIENT_SEND_ERROR device=%s client=%s user=%s error=%s",
            device_id,
            client.id,
            user["username"],
            exc,
        )


def _watch_deadline(client: ClientSession) -> float | None:
    policy = client.watch_policy
    if policy.get("viewer_focus_enabled"):
        return None
    minutes = policy.get("max_session_minutes", 0)
    if not minutes:
        return None
    start = client.watch_since
    if policy.get("viewer_control_renew_enabled") and client.renewed_at is not None:
        start = client.renewed_at
    return start + minutes * 60


def _remaining_limit(client: ClientSession) -> int:
    deadline = _watch_deadline(client)
    if deadline is None:
        return 0
    # Adding the duration to a fractional monotonic clock can round up by one ULP.
    maximum = client.watch_policy["max_session_minutes"] * 60
    return max(1, min(maximum, math.ceil(deadline - time.monotonic())))


def _renew_control_viewer(session, lease, username, control_id, now):
    viewer = session.clients.get(lease.viewer_id)
    if (not viewer or viewer.terminated or viewer.grid_view or viewer.username != username
            or viewer.linked_control_id != control_id or not viewer.watch_policy.get("viewer_control_renew_enabled")):
        return
    deadline = _watch_deadline(viewer)
    if deadline is None or now >= deadline:
        return
    viewer.renewed_at = now
    # Coalesce drag events and never evict video packets for a clock update.
    if viewer.last_limit_notice is not None and now - viewer.last_limit_notice < 1:
        return
    if not viewer.queue.full() and viewer.push_notice({"type": "viewer_limit", "limit_seconds": _remaining_limit(viewer)}):
        viewer.last_limit_notice = now


async def _video_receiver(
    websocket: WebSocket,
    client: ClientSession,
    session,
    device_id: str,
    username: str,
    session_check,
    state: _VideoStreamState,
) -> None:
    activity = ViewerActivity()
    next_video_ping = 0.0
    next_cadence = 0.0
    policy = client.watch_policy or await connection_policy(websocket)
    client.watch_policy = policy
    next_policy = time.monotonic() + 5
    # Incoming messages must not extend the authorization recheck deadline.
    next_check = time.monotonic() + VIDEO_PERMISSION_RECHECK_SECONDS
    try:
        while True:
            if time.monotonic() >= next_policy:
                updated = await connection_policy(websocket)
                if updated != policy:
                    policy = updated
                    client.watch_policy = policy
                    client.push_notice({"type": "viewer_policy", "policy": policy, "limit_seconds": _remaining_limit(client)})
                elif client.renewed_at is not None and client.last_limit_notice != client.renewed_at and not client.queue.full():
                    if client.push_notice({"type": "viewer_limit", "limit_seconds": _remaining_limit(client)}):
                        client.last_limit_notice = client.renewed_at
                next_policy = time.monotonic() + 5
            deadline = _watch_deadline(client)
            if deadline is not None and time.monotonic() >= deadline:
                state.end_reason = "session_limit"
                await websocket.close(code=4410, reason="session_limit")
                return
            mode = activity.expired(policy, client.grid_view, time.monotonic())
            if mode:
                state.end_reason = "viewer_" + mode
                await websocket.close(code=4412, reason=state.end_reason)
                return
            if time.monotonic() >= next_check:
                if not await _run_session_check(session_check):
                    state.end_reason = "session_revoked"
                    log.info(
                        "VIDEO_CLIENT_SESSION_REVOKED device=%s client=%s user=%s",
                        device_id,
                        client.id,
                        username,
                    )
                    await asyncio.wait_for(
                        websocket.close(code=4403, reason="session revoked"),
                        timeout=rt.get("VIDEO_SEND_TIMEOUT_SECONDS", VIDEO_SEND_TIMEOUT_SECONDS),
                    )
                    return
                allowed = await asyncio.to_thread(storage.user_can, username, device_id, "view")
                if not allowed:
                    state.end_reason = "permission_revoked"
                    log.info(
                        "VIDEO_CLIENT_PERMISSION_REVOKED device=%s client=%s user=%s",
                        device_id,
                        client.id,
                        username,
                    )
                    await asyncio.wait_for(
                        websocket.close(code=4403, reason="permission revoked"),
                        timeout=rt.get("VIDEO_SEND_TIMEOUT_SECONDS", VIDEO_SEND_TIMEOUT_SECONDS),
                    )
                    return
                next_check = time.monotonic() + VIDEO_PERMISSION_RECHECK_SECONDS
            wake_at = min(next_policy, next_check)
            stop_at = activity.focus_deadline(policy) if policy.get("viewer_focus_enabled") else deadline
            if stop_at is not None:
                wake_at = min(wake_at, stop_at)
            try:
                text = await asyncio.wait_for(
                    websocket.receive_text(),
                    timeout=max(0.001, wake_at - time.monotonic()),
                )
            except asyncio.TimeoutError:
                continue
            try:
                msg = json.loads(text)
            except json.JSONDecodeError:
                continue
            if not isinstance(msg, dict):
                continue
            # Evaluate the old state before accepting a late focus or activity message.
            if activity.expired(policy, client.grid_view, time.monotonic()):
                continue
            if msg.get("type") == "video_cadence":
                # On-demand summary for this viewer's stream. No timers, DB reads,
                # viewer activity renewal or eviction of queued media.
                token, window = msg.get("token"), msg.get("windowMs")
                now = time.monotonic()
                if (type(token) is int and 0 < token <= 0x7FFFFFFF and type(window) is int
                        and 100 <= window <= 3000 and now >= next_cadence and not client.grid_view
                        and not client.terminated and client.queue.empty() and client.soft_limit() > 1 and session.running):
                    next_cadence = now + 1
                    client.push_notice({"type": "video_cadence", "token": token,
                                        "epoch": session._current_video_generation(),
                                        "sample": session.frame_cadence(now, window)})
                continue
            if msg.get("type") == "video_ping":
                # Best effort only. Never displace a frame or refresh viewer activity.
                token = msg.get("token")
                now = time.monotonic()
                if (type(token) is int and 0 < token <= 0x7FFFFFFF and now >= next_video_ping
                        and not client.rtc_active and client.queue.empty()):
                    next_video_ping = now + 1
                    client.push_notice({"type": "video_pong", "token": token})
                continue
            if msg.get("type") == "rate_ack":
                rate = getattr(session.scrcpy, "auto_rate", None)
                if rate and client.id in rate.samples:
                    rate.samples[client.id].ack(msg, time.monotonic(), client.rtc_active)
                continue
            if msg.get("type") in ("rtc_turn", "rtc_offer", "rtc_connected", "rtc_refresh", "rtc_playing", "rtc_fallback"):
                await state.signal(msg, client, session)
            elif msg.get("type") == "viewer_activity":
                activity.update(msg, time.monotonic(), policy)
            elif msg.get("type") == "viewer_end" and msg.get("mode") in ("idle", "blur", "hidden"):
                state.end_reason = "viewer_" + msg["mode"]
                await websocket.close(code=4412, reason=state.end_reason)
                return
            elif msg.get("type") == "player_reset" and not client.rtc_active:
                session.prime_client(client, reason="player_reset")
    except (WebSocketDisconnect, asyncio.CancelledError):
        raise
    except Exception as exc:
        state.end_reason = "error"
        log.warning(
            "VIDEO_CLIENT_RECV_ERROR device=%s client=%s user=%s error=%s",
            device_id,
            client.id,
            username,
            exc,
        )


async def video_socket(
    websocket: WebSocket,
    user: dict,
    device_id: str,
    exposed_device_id: str | None = None,
    session_check=None,
    audit_callback=None,
):
    if not await _run_session_check(session_check):
        await websocket.close(code=4403, reason="session revoked")
        return
    if not await asyncio.to_thread(storage.user_can, user["username"], device_id, "view"):
        await websocket.close(code=4403)
        return
    username = user["username"]
    if not _reserve_video_connection(username):
        log.warning(
            "VIDEO_CLIENT_LIMIT_REACHED user=%s device=%s limit=%d",
            username,
            device_id,
            rt.get("MAX_VIDEO_CONNECTIONS_PER_USER", MAX_VIDEO_CONNECTIONS_PER_USER),
        )
        await websocket.close(code=4429, reason="too many video connections")
        return
    established = False
    try:
        await websocket.accept()
        try:
            session = await manager.get_or_create(device_id)
        except KeyError:
            await websocket.close(code=4403)
            return
        except Exception as exc:
            log.warning(
                "VIDEO_SESSION_INIT_FAILED device=%s user=%s error=%s",
                device_id,
                username,
                type(exc).__name__,
            )
            await websocket.close(code=4403)
            return
        query_params = getattr(websocket, "query_params", {})
        reservation_token = str(query_params.get("viewer_token") or "").strip()
        browser_id = str(query_params.get("browser_id") or "").strip()[:64]
        grid_view = user.get("role") == "admin" and str(query_params.get("view") or "").strip().lower() == "grid"
        client = ClientSession(
            str(uuid.uuid4()), user["username"], websocket, browser_id=browser_id, grid_view=grid_view
        )
        client.rtc_requested = not grid_view and query_params.get("rtc") == "1"
        if not session.attach_client(client, reservation_token):
            await websocket.close(code=4403 if reservation_token else 1013)
            return
        established = True
    finally:
        if not established:
            _release_video_connection(username)
    watch_session_id: str | None = None
    stream_state = _VideoStreamState()
    watch_started_at_ms = time.time_ns() // 1_000_000
    if reservation_token:
        manager.cancel_reservation_expiry(device_id, reservation_token)
    manager.cancel_disconnect_stop(device_id)
    stream_tasks = []
    try:
        try:
            watch_session_id = await asyncio.to_thread(
                storage.start_viewer_watch,
                username,
                device_id,
                started_at_ms=watch_started_at_ms,
            )
        except Exception as exc:
            # History is observability only; a storage hiccup must never tear down
            # an already-authorized video connection.
            log.warning(
                "VIDEO_WATCH_START_FAILED device=%s user=%s error=%s",
                device_id,
                username,
                type(exc).__name__,
            )
        if watch_session_id and audit_callback:
            try:
                await audit_callback(
                    "viewer_watch_start", outcome="success", severity="info", ts=watch_started_at_ms // 1000,
                    metadata={"watch_session_id": watch_session_id, "client_id": client.id,
                              "started_at_ms": watch_started_at_ms},
                )
            except Exception as exc:
                log.warning("VIDEO_WATCH_AUDIT_FAILED error=%s", type(exc).__name__)
        public_id = exposed_device_id or device_id
        hello = _video_hello_payload(session, client, public_id)
        stream_state.bind_rtc(client, session, hello)
        hello["policy"] = await connection_policy(websocket)
        client.watch_policy = hello["policy"]
        hello["limit_seconds"] = _remaining_limit(client)
        await websocket.send_json(hello)
        # Resume tokens never travel in the WebSocket URL. A reconnecting participant
        # defers the invitation until the ordinary authenticated HTTP attach check.
        try:
            if query_params.get("record_resume") != "1":
                record_registry.attach_client(device_id, client.id, username)
        except Exception:  # noqa: BLE001 - 记录协同失败不能影响观看
            log.exception("MIRROR_RECORD_ATTACH_FAILED device=%s client=%s", device_id, client.id)
        sender_task = asyncio.ensure_future(_video_sender(websocket, client, device_id, user, stream_state, session))
        stream_tasks.append(sender_task)
        receiver_task = asyncio.ensure_future(
            _video_receiver(websocket, client, session, device_id, username, session_check, stream_state)
        )
        stream_tasks.append(receiver_task)
        try:
            await manager.broadcast(
                {
                    "type": "mirror_status",
                    "device_id": device_id,
                    "running": True,
                    "session": session.snapshot(),
                    "reason": "viewer_joined",
                }
            )
        except Exception as exc:
            log.warning("VIDEO_CLIENT_JOIN_BROADCAST_FAILED device=%s client=%s error=%s", device_id, client.id, exc)
        done, _ = await asyncio.wait(stream_tasks, return_when=asyncio.FIRST_COMPLETED)
        for task in done:
            try:
                task.result()
            except WebSocketDisconnect as exc:
                if stream_state.end_reason == "disconnect":
                    stream_state.end_reason = "client_disconnect" if exc.code in (1000, 1001) else "network_loss"
            except asyncio.CancelledError:
                stream_state.end_reason = "cancelled"
            except Exception as exc:
                log.warning(
                    "VIDEO_CLIENT_TASK_ERROR device=%s client=%s user=%s error=%s",
                    device_id,
                    client.id,
                    user["username"],
                    exc,
                )
    except asyncio.CancelledError:
        stream_state.end_reason = "cancelled"
        raise
    except WebSocketDisconnect:
        stream_state.end_reason = "client_disconnect"
    except Exception as exc:
        stream_state.end_reason = "error"
        log.warning(
            "VIDEO_CLIENT_HANDSHAKE_ERROR device=%s client=%s user=%s error=%s",
            device_id,
            client.id,
            user["username"],
            exc,
        )
    finally:
        # Detach before any history or audit I/O, even during a cancelled handshake.
        _release_video_connection(username)
        session.remove_client(client.id)
        departed = session.last_client_left_at
        # The original seat is no longer live. Do not hold its replacement
        # behind unrelated RTC detach, watch history or audit completion.
        try:
            record_registry.note_client_left(device_id, client.id)
        except Exception:  # noqa: BLE001
            log.exception("MIRROR_RECORD_NOTE_LEFT_FAILED device=%s client=%s", device_id, client.id)
        for task in stream_tasks:
            task.cancel()
        if stream_tasks:
            await asyncio.gather(*stream_tasks, return_exceptions=True)
        await stream_state.release_rtc(client)
        if watch_session_id:
            try:
                watch = await asyncio.to_thread(
                    storage.finish_viewer_watch,
                    watch_session_id,
                    end_reason=stream_state.end_reason,
                )
                if watch and audit_callback:
                    await audit_callback(
                        "viewer_watch_end", outcome="success", severity="info", ts=watch["ended_at_ms"] // 1000,
                        reason=stream_state.end_reason,
                        metadata={"watch_session_id": watch_session_id, "client_id": client.id,
                                  "started_at_ms": watch["started_at_ms"], "ended_at_ms": watch["ended_at_ms"],
                                  "duration_ms": watch["duration_ms"]},
                    )
            except Exception as exc:
                log.warning(
                    "VIDEO_WATCH_FINISH_FAILED device=%s user=%s error=%s",
                    device_id,
                    username,
                    type(exc).__name__,
                )
        if departed is not None:
            abnormal = stream_state.end_reason in ("network_loss", "error", "disconnect", "cancelled")
            delay = await asyncio.to_thread(disconnect_stop_delay_seconds, abnormal)
            if session.last_client_left_at == departed:
                session.disconnect_delay = delay
                manager.schedule_disconnect_stop(device_id, session, delay_seconds=delay)
        if client.linked_control_id and stream_state.end_reason in ("viewer_idle", "viewer_hidden", "viewer_blur", "session_limit"):
            await asyncio.to_thread(release_control_lock, device_id, username,
                                    client_id=client.linked_control_id, only_if_owned=True)
        try:
            await manager.broadcast(
                {
                    "type": "mirror_status",
                    "device_id": device_id,
                    "running": session.running,
                    "session": session.snapshot(),
                    "reason": "viewer_left",
                }
            )
        except Exception as exc:
            log.warning("VIDEO_CLIENT_LEAVE_BROADCAST_FAILED device=%s client=%s error=%s", device_id, client.id, exc)


async def control_socket(
    websocket: WebSocket,
    user: dict,
    device_id: str,
    exposed_device_id: str | None = None,
    audit_callback: ControlAuditCallback | None = None,
    session_check=None,
):
    if not await _run_session_check(session_check):
        await websocket.close(code=4403, reason="session revoked")
        return
    if not await asyncio.to_thread(storage.user_can, user["username"], device_id, "control"):
        await _emit_control_audit(
            audit_callback,
            "control_acquire",
            outcome="denied",
            reason="device_permission_denied",
            severity="warning",
            metadata={"channel": "websocket"},
        )
        await websocket.close(code=4403)
        return
    await websocket.accept()
    client_id = str(uuid.uuid4())
    lease = ControlLeaseState()
    hello_lock = public_lock_payload(
        await asyncio.to_thread(storage.get_lock, device_id),
        exposed_device_id or device_id,
    )
    await websocket.send_json(
        {
            "type": "hello",
            "client_id": client_id,
            "device_id": exposed_device_id or device_id,
            "lock": hello_lock,
        }
    )
    try:
        next_policy = 0.0
        idle_seconds = 0
        warned_until = None
        session_verified_until = 0.0
        while True:
            # Do not let an idle control connection bypass revocation checks.
            # A receive timeout gives the session and permission checks a
            # bounded upper latency even when the browser sends no input.
            try:
                message = await asyncio.wait_for(
                    websocket.receive(),
                    timeout=min(5, CONTROL_PERMISSION_RECHECK_INTERVAL),
                )
            except asyncio.TimeoutError:
                message = None
            if message is not None and message.get("type") == "websocket.disconnect":
                break
            if time.monotonic() >= session_verified_until:
                if not await _run_session_check(session_check):
                    await _emit_control_audit(
                        audit_callback,
                        "control_release",
                        outcome="denied",
                        reason="session_revoked",
                        severity="warning",
                        metadata={"channel": "websocket"},
                    )
                    await websocket.close(code=4403, reason="session revoked")
                    return
                session_verified_until = time.monotonic() + CONTROL_PERMISSION_RECHECK_INTERVAL
            if not lease.permission_is_verified():
                if not await asyncio.to_thread(storage.user_can, user["username"], device_id, "control"):
                    await _emit_control_audit(
                        audit_callback,
                        "control_release",
                        outcome="denied",
                        reason="permission_revoked",
                        severity="warning",
                        metadata={"channel": "websocket"},
                    )
                    await websocket.close(code=4403)
                    return
                lease.mark_permission_verified()
            now = time.monotonic()
            if now >= next_policy:
                policy = await connection_policy(websocket)
                idle_seconds = 60 * policy["control_idle_minutes"]
                next_policy = now + 5
            deadline = lease.last_input + idle_seconds if idle_seconds and lease.last_input is not None else None
            warning = deadline if deadline and 0 < deadline - now <= policy["viewer_warning_seconds"] else None
            if bool(warning) != bool(warned_until) or (warning and abs(warning - warned_until) >= 1):
                warned_until = warning
                await websocket.send_json({"type": "control_countdown", "seconds": warning - now if warning else 0})
            if deadline and now >= deadline:
                lease.clear()
                released = await asyncio.to_thread(release_control_lock, device_id, user["username"],
                                                   client_id=client_id, only_if_owned=True)
                if released:
                    await websocket.send_json({"type": "control_released", "ok": True, "reason": "control_idle"})
                    await _emit_control_audit(audit_callback, "control_release", outcome="success",
                                              reason="control_idle", severity="info", metadata={"channel": "websocket"})
                    await manager.broadcast({"type": "control_lock", "device_id": device_id,
                                             "lock": await asyncio.to_thread(storage.get_lock, device_id)})
                    continue
            if message is None:
                continue
            if message.get("text") is not None:
                await handle_control_text(
                    websocket,
                    user,
                    device_id,
                    client_id,
                    message["text"],
                    lease,
                    audit_callback=audit_callback,
                    exposed_device_id=exposed_device_id,
                )
            elif message.get("bytes") is not None:
                await handle_control_bytes(
                    websocket,
                    user,
                    device_id,
                    client_id,
                    message["bytes"],
                    lease,
                    exposed_device_id=exposed_device_id,
                )
    except WebSocketDisconnect:
        pass
    except KeyError:
        await websocket.close(code=4403)
    finally:
        released = release_control_lock(
            device_id,
            user["username"],
            force=False,
            client_id=client_id,
            only_if_owned=True,
        )
        if released:
            await _emit_control_audit(
                audit_callback,
                "control_release",
                outcome="success",
                reason="connection_closed",
                severity="info",
                metadata={"channel": "websocket", "automatic": True},
            )
        closed_lock = await asyncio.to_thread(storage.get_lock, device_id)
        await manager.broadcast({"type": "control_lock", "device_id": device_id, "lock": closed_lock})


async def handle_control_text(
    websocket: WebSocket,
    user: dict,
    device_id: str,
    client_id: str,
    text: str,
    lease: ControlLeaseState | None = None,
    audit_callback: ControlAuditCallback | None = None,
    exposed_device_id: str | None = None,
):
    public_device_id = exposed_device_id or device_id
    try:
        data = json.loads(text)
    except json.JSONDecodeError:
        await websocket.send_json({"type": "error", "error": "invalid json"})
        return
    if not isinstance(data, dict):
        await websocket.send_json({"type": "error", "error": "invalid json"})
        return
    msg_type = data.get("type")
    if msg_type == "bind_viewer":
        session = manager.sessions.get(device_id)
        viewer = session.clients.get(str(data.get("id"))) if session else None
        if viewer and viewer.username == user["username"] and not viewer.grid_view:
            viewer.linked_control_id = client_id
            if lease:
                lease.viewer_id = viewer.id
        return
    if msg_type in {"acquire_control", "takeover_control"}:
        takeover = msg_type == "takeover_control"
        try:
            only_if_free = parse_bool_strict(data.get("only_if_free", False))
            force = takeover or (
                user.get("role") == "admin"
                and "force" in data
                and parse_bool_strict(data.get("force"))
            )
        except InvalidBooleanValue:
            await websocket.send_json({"type": "error", "error": "invalid control message"})
            return
        result, epoch = acquire_control_lock(
            device_id, user["username"], client_id, force=force, only_if_free=only_if_free
        )
        await _emit_control_audit(
            audit_callback,
            "control_takeover" if takeover else "control_acquire",
            outcome="success" if result.get("ok") else "denied",
            reason="" if result.get("ok") else "control_occupied",
            severity="info" if result.get("ok") else "warning",
            metadata={"channel": "websocket", "force": force, "takeover": takeover, "only_if_free": only_if_free},
        )
        if lease:
            if result.get("ok"):
                if lease.last_input is None:
                    lease.last_input = time.monotonic()
                lease.mark_verified(epoch)
            else:
                lease.clear()
        acquired_lock = public_lock_payload(
            await asyncio.to_thread(storage.get_lock, device_id),
            public_device_id,
        )
        await websocket.send_json(
            {
                "type": "control_lock",
                **result,
                "lock": acquired_lock,
            }
        )
        await manager.broadcast({"type": "control_lock", "device_id": device_id, "lock": acquired_lock})
        return
    if msg_type == "control_keepalive":
        ok, epoch = renew_control_lock(device_id, user["username"], client_id, ttl_seconds=90)
        if lease:
            if ok:
                lease.mark_verified(epoch)
            else:
                lease.clear()
        lock = public_lock_payload(await asyncio.to_thread(storage.get_lock, device_id), public_device_id)
        await websocket.send_json(
            {
                "type": "control_lock",
                "ok": ok,
                "owner": lock.get("username") if lock else None,
                "expires_at": lock.get("expires_at") if lock else None,
                "lock": lock,
            }
        )
        return
    if msg_type == "release_control":
        ok = release_control_lock(device_id, user["username"], force=user.get("role") == "admin", client_id=client_id)
        await _emit_control_audit(
            audit_callback,
            "control_release",
            outcome="success" if ok else "denied",
            reason="" if ok else "not_lock_owner",
            severity="info" if ok else "warning",
            metadata={"channel": "websocket", "force": user.get("role") == "admin"},
        )
        if lease:
            lease.clear()
        await websocket.send_json({"type": "control_released", "ok": ok})
        released_lock = await asyncio.to_thread(storage.get_lock, device_id)
        await manager.broadcast({"type": "control_lock", "device_id": device_id, "lock": released_lock})
        return
    if msg_type == "control_base64":
        encoded = data.get("data")
        if not isinstance(encoded, str) or not encoded or len(encoded) > SCRCPY_CLIENT_CONTROL_MAX_BASE64_CHARS:
            await websocket.send_json({"type": "error", "error": "invalid control payload"})
            return
        try:
            payload = base64.b64decode(encoded, validate=True)
        except Exception:
            await websocket.send_json({"type": "error", "error": "invalid control payload"})
            return
        if not payload:
            await websocket.send_json({"type": "error", "error": "invalid control payload"})
            return
        await handle_control_bytes(
            websocket,
            user,
            device_id,
            client_id,
            payload,
            lease,
            exposed_device_id=exposed_device_id,
        )
        return
    if msg_type == "player_reset":
        session = await manager.get_or_create(device_id)
        for client in session.clients.values():
            if client.username == user["username"]:
                session.prime_client(client, reason="control_player_reset")
        return
    await websocket.send_json({"type": "error", "error": "unknown control message"})


async def handle_control_bytes(
    websocket: WebSocket,
    user: dict,
    device_id: str,
    client_id: str,
    payload: bytes,
    lease: ControlLeaseState | None = None,
    exposed_device_id: str | None = None,
):
    public_device_id = exposed_device_id or device_id
    if not payload:
        await websocket.send_json({"type": "error", "error": "invalid control payload"})
        return
    valid_payload, invalid_reason = validate_client_control_payload(payload)
    if not valid_payload:
        log.debug(
            "CONTROL_PAYLOAD_REJECTED device=%s user=%s reason=%s type=%s bytes=%s",
            device_id,
            user.get("username"),
            invalid_reason,
            payload[0] if payload else None,
            len(payload),
        )
        await websocket.send_json({"type": "error", "error": "invalid control payload"})
        return
    epoch = control_lock_epoch(device_id)
    verified = bool(lease and lease.is_verified(epoch))
    if not verified:
        verified, epoch = await asyncio.to_thread(
            renew_control_lock,
            device_id,
            user["username"],
            client_id,
            ttl_seconds=90,
        )
        if lease:
            if verified:
                lease.mark_verified(epoch)
            else:
                lease.clear()
    if not verified:
        lock = await asyncio.to_thread(storage.get_lock, device_id)
        await websocket.send_json(
            {
                "type": "control_lock",
                "ok": False,
                "lock": public_lock_payload(lock, public_device_id),
            }
        )
        return
    session = await manager.get_or_create(device_id)
    ok = await asyncio.to_thread(session.send_control_for_epoch, payload, epoch)
    if ok and lease:
        lease.last_input = time.monotonic()
        if lease.viewer_id and payload[0] in (0, 1, 2, 3, 4, 9):
            _renew_control_viewer(session, lease, user["username"], client_id, lease.last_input)
    if not ok:
        if control_lock_epoch(device_id) != epoch:
            lock = await asyncio.to_thread(storage.get_lock, device_id)
            await websocket.send_json(
                {
                    "type": "control_lock",
                    "ok": False,
                    "lock": public_lock_payload(lock, public_device_id),
                }
            )
            return
        log.warning(
            "CONTROL_SEND_FAILED device=%s user=%s error=%s",
            device_id,
            user.get("username"),
            session.last_error,
        )
        await websocket.send_json(
            {
                "type": "control_error",
                "error": i18n.translate("server.error.request_failed"),
            }
        )
