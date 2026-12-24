import asyncio
import logging
import struct
import threading
import time
import uuid
from collections import deque
from dataclasses import dataclass, field
from typing import Any, Awaitable, Callable

from fastapi import WebSocket

from scrcpy import SCRCPY_SERVER_VERSION, Scrcpy
from .codec_probe import resolve as resolve_encoder, supported_limits
from . import storage
from .config import env_float as _read_env_float
from .config import env_int as _read_env_int
from .config import env_str as _read_env_str
from . import runtime_settings as rt
from .rtc_bridge import RTCBridge
from .config_defaults import DEFAULTS
from .adb_monitor import adb_monitor
from .h264 import (
    H264AccessUnit,
    H264AccessUnitAssembler,
    H264AnnexBParser,
    H264_NAL_IDR,
    H264_NAL_PPS,
    H264_NAL_SPS,
    annexb_nal_units,
    annexb_nal_types,
    is_annexb,
    is_first_vcl_nal,
    nal_type,
    normalize_h264_payload,
)
from .scrcpy_demuxer import ScrcpyProtocolDemuxer, ScrcpyPacket
from .video_options import enabled_stream_modes_value, public_video_options, settings_to_video_options, signature, stream_mode_or_default

VIDEO_QUEUE_MAXSIZE = max(8, _read_env_int("VIDEO_QUEUE_MAXSIZE", DEFAULTS["VIDEO_QUEUE_MAXSIZE"]))
# Keep a small item-count soft limit even when no byte-level override is set.
# This preserves the slow-viewer recovery boundary used by the existing
# queue tests and avoids allowing a bounded queue to fill with stale frames.
#
# 8 items（60fps 下约 130ms）而不是 3（约 50ms）：多个观看端同时解码时，浏览器
# 主线程一次 GC/重排就可能让某个观看端 50ms 以上不读 socket，3 帧的阈值会把这种
# 抖动直接升级成「丢帧 → 补关键帧 → 请求编码器重置」，观看端就会看到反复黑闪。
# 代价是观看端真的卡住时要多缓冲几帧才会被重置（延迟上限略有上升，客户端还有
# 延迟回跳兜底），可用 VIDEO_QUEUE_SOFT_LIMIT 调回。
VIDEO_QUEUE_SOFT_LIMIT = max(
    0,
    _read_env_int("VIDEO_QUEUE_SOFT_LIMIT", DEFAULTS["VIDEO_QUEUE_SOFT_LIMIT"]),
)
VIDEO_QUEUE_MAX_BYTES = max(
    256 * 1024,
    _read_env_int("VIDEO_QUEUE_MAX_BYTES", DEFAULTS["VIDEO_QUEUE_MAX_BYTES"]),
)
RAW_V2_MAX_PACKET_BYTES = max(
    VIDEO_QUEUE_MAX_BYTES,
    _read_env_int("SCRCPY_RAW_MAX_PACKET_BYTES", DEFAULTS["SCRCPY_RAW_MAX_PACKET_BYTES"]),
)
VIDEO_RESET_COOLDOWN = max(
    0.1,
    _read_env_float("VIDEO_RESET_COOLDOWN", DEFAULTS["VIDEO_RESET_COOLDOWN"]),
)
# Leave a short window for an IDR already in flight before asking a lone
# viewer's capture to reset. Measure cached GOP span against the newest video
# picture, not against wall-clock silence after a static screen stops changing.
_RTC_RAW_IDR_GRACE_SECONDS = 0.20
_RTC_RAW_BOOTSTRAP_MAX_SPAN_SECONDS = 2.0
CONTROL_LEASE_VERIFY_INTERVAL = max(
    0.5,
    _read_env_float("CONTROL_LEASE_VERIFY_INTERVAL", DEFAULTS["CONTROL_LEASE_VERIFY_INTERVAL"]),
)
CONTROL_PERMISSION_RECHECK_INTERVAL = max(
    1.0,
    _read_env_float(
        "CONTROL_PERMISSION_RECHECK_INTERVAL",
        DEFAULTS["CONTROL_PERMISSION_RECHECK_INTERVAL"],
    ),
)
SCRCPY_RESET_VIDEO_MESSAGE = b"\x11"
SCRCPY_CLIENT_TEXT_MAX_BYTES = 300
# The scrcpy server injects text events through KeyCharacterMap, which only
# resolves characters present in the virtual keyboard layout: CJK and emoji are
# dropped with "Could not inject char".  The clipboard control message is the
# supported carrier for arbitrary UTF-8 text, so the gateway also accepts it.
# Keep this cap well below the upstream limit (256 KiB) and the WebSocket frame
# limit so one text submission always fits a single frame.
SCRCPY_CLIENT_CLIPBOARD_MAX_BYTES = 4096
SCRCPY_CLIENT_CONTROL_MAX_BYTES = max(
    5 + SCRCPY_CLIENT_TEXT_MAX_BYTES,
    14 + SCRCPY_CLIENT_CLIPBOARD_MAX_BYTES,
)
SCRCPY_CLIENT_CONTROL_MAX_BASE64_CHARS = ((SCRCPY_CLIENT_CONTROL_MAX_BYTES + 2) // 3) * 4
# type 9 = set clipboard (sequence + paste flag + UTF-8 text), see ScrcpyInput.
SCRCPY_ALLOWED_CLIENT_CONTROL_TYPES = frozenset({0, 1, 2, 3, 4, 5, 6, 7, 9, 10})
SCRCPY_STREAM_MODE = _read_env_str("SCRCPY_STREAM_MODE", DEFAULTS["SCRCPY_STREAM_MODE"]).lower() or DEFAULTS["SCRCPY_STREAM_MODE"]
STREAM_HEALTH_TIMEOUT = _read_env_float(
    "SCRCPY_STREAM_HEALTH_TIMEOUT",
    DEFAULTS["SCRCPY_STREAM_HEALTH_TIMEOUT"],
)
# Do not hold the HTTP start request until a video keyframe arrives.  ADB and
# WebSocket setup are the transport readiness boundary; the browser can then
# receive a cached keyframe or request a reset without the request timing out
# behind a slow encoder/network path.  Half a second still catches an encoder
# that is already producing its first IDR, while keeping the browser from
# waiting for the normal one-second scrcpy IDR interval before opening video.
STREAM_START_RESPONSE_TIMEOUT = max(
    0.25,
    min(
        STREAM_HEALTH_TIMEOUT,
        _read_env_float(
            "SCRCPY_STREAM_START_RESPONSE_TIMEOUT",
            DEFAULTS["SCRCPY_STREAM_START_RESPONSE_TIMEOUT"],
        ),
    ),
)
VIEWER_RESERVATION_TTL = max(
    5.0,
    _read_env_float("MIRROR_VIEWER_RESERVATION_TTL", DEFAULTS["MIRROR_VIEWER_RESERVATION_TTL"]),
)
VIEWER_DISCONNECT_GRACE = max(
    1.0,
    _read_env_float("MIRROR_VIEWER_DISCONNECT_GRACE", DEFAULTS["MIRROR_VIEWER_DISCONNECT_GRACE"]),
)
VIDEO_PERMISSION_RECHECK_SECONDS = max(
    2.0,
    _read_env_float("VIDEO_PERMISSION_RECHECK_SECONDS", DEFAULTS["VIDEO_PERMISSION_RECHECK_SECONDS"]),
)
# A client that cannot accept a frame for several seconds is already showing
# stale content. Drop it promptly so other viewers and control messages keep
# the event loop responsive; the browser's bounded reconnect path can recover.
VIDEO_SEND_TIMEOUT_SECONDS = max(
    1.0,
    _read_env_float("VIDEO_SEND_TIMEOUT_SECONDS", DEFAULTS["VIDEO_SEND_TIMEOUT_SECONDS"]),
)
# One browser tab keeps one video socket per grid tile, so the grid view needs
# a slot for every tile: the workspace grid is fixed at 12 slots (see
# ``static/shared/mirror-grid.js``) and the limit matches it. Raise the
# environment value only together with the client slot count, otherwise the
# extra tiles are rejected with close code 4429 and stay black.
MAX_VIDEO_CONNECTIONS_PER_USER = max(
    1,
    _read_env_int("MAX_VIDEO_CONNECTIONS_PER_USER", DEFAULTS["MAX_VIDEO_CONNECTIONS_PER_USER"]),
)
try:
    _mirror_cancel_cleanup_timeout = _read_env_float(
        "MIRROR_CANCEL_CLEANUP_TIMEOUT_SECONDS",
        DEFAULTS["MIRROR_CANCEL_CLEANUP_TIMEOUT_SECONDS"],
    )
except (TypeError, ValueError):
    _mirror_cancel_cleanup_timeout = 10.0
MIRROR_CANCEL_CLEANUP_TIMEOUT_SECONDS = max(
    1.0,
    min(60.0, _mirror_cancel_cleanup_timeout),
)
_control_epoch_lock = threading.RLock()
_control_device_locks: dict[str, threading.Lock] = {}
_control_lock_epochs: dict[str, int] = {}
log = logging.getLogger("webscrcpy.mirror")
ControlAuditCallback = Callable[..., Awaitable[None]]
_AUTO_BUDGET_EPOCH = uuid.uuid4().hex


def auto_budget_observation() -> dict[str, Any]:
    return {
        "auto_budget_epoch": _AUTO_BUDGET_EPOCH,
        "auto_budget_observed_us": time.monotonic_ns() // 1_000,
    }


def _mirror_manager():
    """Resolve the process-wide manager lazily to keep the runtime acyclic."""
    from .mirror_manager import manager

    return manager

RAW_V2_MAGIC = b"SGV2"
RAW_V2_VERSION = 1
RAW_V2_HEADER_LENGTH = 32
RAW_V2_FLAG_KEYFRAME = 0x01
RAW_V2_FLAG_CONFIG = 0x02
RAW_V2_FLAG_DISCONTINUITY = 0x04
RAW_V2_HEADER = struct.Struct(">4sBBHIIQHHI")


def read_capture_display_rotation(address: str) -> int | None:
    """Best-effort read of the device's current display rotation (0..3).

    Baseline for the opt-in encoder compatibility workaround. Normal rotation is
    handled by scrcpy itself. Never raises: unknown rotation disables the workaround.
    """
    try:
        from adb_manager import ADBManager

        return ADBManager().device_display_rotation(address)
    except Exception:
        return None


def _raw_v2_sequence(payload: bytes | bytearray | memoryview) -> int | None:
    """Read a trusted Raw v2 sequence without copying the video payload."""
    raw = memoryview(payload)
    if len(raw) < RAW_V2_HEADER_LENGTH or bytes(raw[:4]) != RAW_V2_MAGIC:
        return None
    return int.from_bytes(raw[8:12], "big")


def _raw_sequence_is_newer(next_sequence: int, current_sequence: int | None) -> bool:
    if current_sequence is None:
        return True
    distance = (int(next_sequence) - int(current_sequence)) & 0xFFFFFFFF
    return distance != 0 and distance < 0x80000000


@dataclass(frozen=True)
class RawV2Packet:
    frame_sequence: int
    config_generation: int
    arrival_timestamp_us: int
    width: int
    height: int
    payload: bytes
    keyframe: bool = False
    contains_config: bool = False
    discontinuity: bool = False


def pack_raw_v2_packet(packet: RawV2Packet, *, max_packet_bytes: int = RAW_V2_MAX_PACKET_BYTES) -> bytes:
    payload = bytes(packet.payload)
    width = int(packet.width)
    height = int(packet.height)
    if len(payload) > 0xFFFFFFFF:
        raise ValueError("raw v2 payload is too large")
    if not 0 <= width <= 0xFFFF or not 0 <= height <= 0xFFFF:
        raise ValueError("raw v2 dimensions are out of range")
    if not 0 <= int(packet.frame_sequence) <= 0xFFFFFFFF:
        raise ValueError("raw v2 frame sequence is out of range")
    if not 0 <= int(packet.config_generation) <= 0xFFFFFFFF:
        raise ValueError("raw v2 config generation is out of range")
    timestamp = int(packet.arrival_timestamp_us)
    if not 0 <= timestamp <= 0xFFFFFFFFFFFFFFFF:
        raise ValueError("raw v2 timestamp is out of range")
    flags = 0
    if packet.keyframe:
        flags |= RAW_V2_FLAG_KEYFRAME
    if packet.contains_config:
        flags |= RAW_V2_FLAG_CONFIG
    if packet.discontinuity:
        flags |= RAW_V2_FLAG_DISCONTINUITY
    if RAW_V2_HEADER_LENGTH + len(payload) > int(max_packet_bytes):
        raise ValueError("raw v2 packet exceeds configured limit")
    return RAW_V2_HEADER.pack(
        RAW_V2_MAGIC,
        RAW_V2_VERSION,
        flags,
        RAW_V2_HEADER_LENGTH,
        int(packet.frame_sequence),
        int(packet.config_generation),
        timestamp,
        width,
        height,
        len(payload),
    ) + payload


def unpack_raw_v2_packet(data: bytes | bytearray, *, max_packet_bytes: int = RAW_V2_MAX_PACKET_BYTES) -> RawV2Packet:
    raw = bytes(data)
    if len(raw) < RAW_V2_HEADER_LENGTH:
        raise ValueError("raw v2 packet is shorter than its header")
    magic, version, flags, header_length, sequence, generation, timestamp, width, height, payload_length = (
        RAW_V2_HEADER.unpack_from(raw)
    )
    if magic != RAW_V2_MAGIC:
        raise ValueError("raw v2 packet has invalid magic")
    if version != RAW_V2_VERSION:
        raise ValueError("raw v2 packet has unsupported version")
    if header_length != RAW_V2_HEADER_LENGTH:
        raise ValueError("raw v2 packet has invalid header length")
    known_flags = RAW_V2_FLAG_KEYFRAME | RAW_V2_FLAG_CONFIG | RAW_V2_FLAG_DISCONTINUITY
    if flags & ~known_flags:
        raise ValueError("raw v2 packet has unknown flags")
    if payload_length > int(max_packet_bytes) - RAW_V2_HEADER_LENGTH:
        raise ValueError("raw v2 payload exceeds configured limit")
    if header_length + payload_length != len(raw):
        raise ValueError("raw v2 payload length does not match packet")
    return RawV2Packet(
        frame_sequence=sequence,
        config_generation=generation,
        arrival_timestamp_us=timestamp,
        width=width,
        height=height,
        payload=raw[header_length:],
        keyframe=bool(flags & RAW_V2_FLAG_KEYFRAME),
        contains_config=bool(flags & RAW_V2_FLAG_CONFIG),
        discontinuity=bool(flags & RAW_V2_FLAG_DISCONTINUITY),
    )

def _stream_mode() -> str:
    try:
        settings = storage.get_settings(
            ["scrcpy_stream_mode", "scrcpy_enabled_stream_modes"]
        )
        configured = settings.get("scrcpy_stream_mode", SCRCPY_STREAM_MODE)
        enabled = enabled_stream_modes_value(
            settings.get("scrcpy_enabled_stream_modes", "raw")
        )
    except Exception:
        configured = SCRCPY_STREAM_MODE
        enabled = ("raw",)
    configured = str(configured or "raw").strip().lower()
    configured = configured if configured in ("raw", "protocol", "legacy") else "raw"
    return stream_mode_or_default(configured, enabled)


def control_lock_epoch(device_id: str) -> int:
    with _control_epoch_lock:
        return _control_lock_epochs.get(device_id, 0)


def _bump_control_lock_epoch(device_id: str) -> int:
    epoch = _control_lock_epochs.get(device_id, 0) + 1
    _control_lock_epochs[device_id] = epoch
    return epoch


def _control_device_lock(device_id: str) -> threading.Lock:
    with _control_epoch_lock:
        return _control_device_locks.setdefault(device_id, threading.Lock())


def invalidate_control_epoch(device_id: str) -> None:
    """Require existing control connections to revalidate before dispatching more input."""
    with _control_device_lock(device_id), _control_epoch_lock:
        _bump_control_lock_epoch(device_id)


def acquire_control_lock(
    device_id: str, username: str, client_id: str, *, force: bool = False, only_if_free: bool = False,
) -> tuple[dict[str, Any], int]:
    with _control_device_lock(device_id):
        result = storage.acquire_lock(device_id, username, client_id, force=force, only_if_free=only_if_free)
        with _control_epoch_lock:
            epoch = _bump_control_lock_epoch(device_id) if result.get("ok") else _control_lock_epochs.get(device_id, 0)
        return result, epoch


def renew_control_lock(device_id: str, username: str, client_id: str, *, ttl_seconds: int = 90) -> tuple[bool, int]:
    with _control_device_lock(device_id):
        ok = storage.renew_lock(device_id, username, client_id, ttl_seconds=ttl_seconds)
        with _control_epoch_lock:
            return ok, _control_lock_epochs.get(device_id, 0)


def release_control_lock(
    device_id: str,
    username: str,
    *,
    force: bool = False,
    client_id: str | None = None,
    only_if_owned: bool = False,
) -> bool:
    with _control_device_lock(device_id):
        if only_if_owned and (
            client_id is None or not storage.lock_owned_by(device_id, username, client_id)
        ):
            return False
        ok = storage.release_lock(device_id, username, force=force, client_id=client_id)
        if ok:
            with _control_epoch_lock:
                _bump_control_lock_epoch(device_id)
        return ok


@dataclass(frozen=True)
class StreamReset:
    generation: int
    video: dict[str, Any] | None = None


@dataclass(frozen=True)
class StreamTermination:
    code: int = 4410
    reason: str = "stream stopped"


@dataclass(frozen=True)
class StreamNotice:
    """服务端经同一条视频 WebSocket 下发的 JSON 通知（控制面，不占视频语义）。

    用于「投屏记录」这类跨观看端协同：邀请、请上传、参与者状态、汇总回传。
    通知与视频帧共用队列，但在 clear_queue() 里被保留 —— 丢一帧无所谓，
    丢一条邀请/上传请求会让整次记录静默失败。
    """

    payload: dict[str, Any]


@dataclass(frozen=True)
class RawFallbackWait:
    generation: int
    source: Scrcpy


@dataclass
class ClientSession:
    id: str
    username: str
    websocket: WebSocket
    viewer_token: str = ""
    # 浏览器侧的稳定设备标识（localStorage 里的一份随机 id）：连接级 id 每次都变，
    # 用它才能判断「是不是同一台设备」（投屏记录面板与导出都显示它）。
    browser_id: str = ""
    # 宫格观看端：宫格一路多端混进单画面的记录里只会互相干扰，因此不参与投屏记录。
    grid_view: bool = False
    linked_control_id: str = ""
    watch_since: float = field(default_factory=time.monotonic, init=False)
    renewed_at: float | None = field(default=None, init=False)
    last_limit_notice: float | None = field(default=None, init=False)
    watch_policy: dict = field(default_factory=dict, init=False)
    connected_at: int = field(default_factory=lambda: int(time.time()))
    queue: asyncio.Queue = field(default_factory=lambda: asyncio.Queue(maxsize=rt.get("VIDEO_QUEUE_MAXSIZE", VIDEO_QUEUE_MAXSIZE)))
    queue_max_bytes: int = field(default_factory=lambda: rt.get("VIDEO_QUEUE_MAX_BYTES", VIDEO_QUEUE_MAX_BYTES))
    queue_limit: int = field(default_factory=lambda: rt.get("VIDEO_QUEUE_SOFT_LIMIT", VIDEO_QUEUE_SOFT_LIMIT), init=False)
    queue_bytes: int = 0
    drops: int = 0
    needs_keyframe: bool = True
    last_raw_sequence_delivered: int | None = None
    rtc_requested: bool = False
    rtc_active: bool = False
    raw_after_rtc: bool = False
    terminated: bool = False
    raw_fallback_wait: RawFallbackWait | None = field(default=None, repr=False, compare=False)
    # Remember only this live connection's explicit refusal, not a browser/account identity.
    declined_record_session: str = field(default="", repr=False, compare=False)

    def control_lease_ids(self) -> tuple[str, ...]:
        """A control WebSocket has its own ID, separate from the video viewer."""
        # Older leases (including admin assignment to a viewer) can still
        # use the video ID directly.
        return (self.linked_control_id, self.id) if self.linked_control_id else (self.id,)

    def clear_queue(self, *, keep_reset: bool = True) -> None:
        """Drop queued frames while preserving control-plane signals.

        A congested queue is cleared from the producer side while the video
        sender is blocked in ``send_bytes``.  Dropping the ``StreamTermination``
        (or the ``None`` stream-ended sentinel) in that window would leave the
        WebSocket open forever, and dropping a ``StreamNotice`` (投屏记录邀请/上传请求)
        would silently break cross-viewer coordination, so both survive a clear.
        """
        terminal: list[Any] = []
        queued_bytes = 0
        while True:
            try:
                queued = self.queue.get_nowait()
            except asyncio.QueueEmpty:
                break
            if isinstance(queued, (bytes, bytearray, memoryview)):
                queued_bytes += len(queued)
            elif isinstance(queued, StreamReset):
                if keep_reset:
                    terminal.append(queued)
            elif queued is None or isinstance(queued, (StreamTermination, StreamNotice)):
                terminal.append(queued)
        self.queue_bytes = max(0, self.queue_bytes - queued_bytes)
        for item in terminal:
            try:
                self.queue.put_nowait(item)
            except asyncio.QueueFull:
                break

    def push_notice(self, payload: dict[str, Any]) -> bool:
        """Queue a JSON notice for this viewer; returns False when it cannot fit."""
        if self.terminated:
            return False
        notice = StreamNotice(payload)
        try:
            self.queue.put_nowait(notice)
            return True
        except asyncio.QueueFull:
            self.clear_queue()
            self.needs_keyframe = True
            try:
                self.queue.put_nowait(notice)
                return True
            except asyncio.QueueFull:
                return False

    async def get_frame(self) -> bytes | StreamReset | StreamTermination | StreamNotice | None:
        frame = await self.queue.get()
        if isinstance(frame, (bytes, bytearray, memoryview)):
            self.queue_bytes = max(0, self.queue_bytes - len(frame))
            sequence = _raw_v2_sequence(frame)
            if sequence is not None:
                self.last_raw_sequence_delivered = sequence
        return frame

    def terminate(self, code: int = 4410, reason: str = "stream stopped") -> None:
        """Close this viewer: no further frames are accepted, termination is queued."""
        if self.terminated:
            return
        self.terminated = True
        self.clear_queue(keep_reset=False)
        if self.queue.full():
            self.queue.get_nowait()
        self.queue.put_nowait(StreamTermination(code=code, reason=reason))

    def soft_limit(self) -> int:
        maxsize = self.queue.maxsize or VIDEO_QUEUE_MAXSIZE
        if self.queue_limit <= 0:
            return maxsize
        if self.queue_limit >= maxsize:
            return max(1, int(maxsize * 0.75))
        return max(1, self.queue_limit)

    def _push_payload(self, payload: bytes, *, keyframe: bool = False) -> bool:
        if self.terminated:
            return False
        if self.needs_keyframe and not keyframe:
            return False
        if len(payload) > self.queue_max_bytes:
            self.drops += 1
            self.needs_keyframe = True
            return True
        if self.queue.qsize() >= self.soft_limit() or self.queue_bytes + len(payload) > self.queue_max_bytes:
            self.clear_queue()
            self.drops += 1
            self.needs_keyframe = True
            if not keyframe:
                return True
        try:
            self.queue.put_nowait(payload)
            self.queue_bytes += len(payload)
            if keyframe:
                self.needs_keyframe = False
        except asyncio.QueueFull:
            self.clear_queue()
            self.drops += 1
            self.needs_keyframe = True
            return True
        return False

    def push_frame(self, frame: bytes, keyframe: bool = False, config: bytes = b"") -> bool:
        payload = bytes(config) + bytes(frame) if keyframe and config else bytes(frame)
        return self._push_payload(payload, keyframe=keyframe)

    def push_access_unit(self, packet: bytes, *, keyframe: bool = False) -> bool:
        return self._push_payload(bytes(packet), keyframe=keyframe)

    def recover_with_raw_keyframe(self, packet: bytes) -> bool:
        """Replace a dropped client's queue with a newer decoder-ready packet."""
        if self.terminated or not self.needs_keyframe:
            return False
        sequence = _raw_v2_sequence(packet)
        if sequence is None or not _raw_sequence_is_newer(sequence, self.last_raw_sequence_delivered):
            return False
        self.clear_queue()
        self.needs_keyframe = True
        return not self.push_access_unit(packet, keyframe=True)

    def recover_with_legacy_keyframe(self, nal: bytes, config: bytes) -> bool:
        """Replace a dropped legacy client's queue with the latest keyframe."""
        if self.terminated or not self.needs_keyframe:
            return False
        self.clear_queue()
        self.needs_keyframe = True
        return not self.push_frame(nal, keyframe=True, config=config)

    def push_stream_reset(self, generation: int, video: dict[str, Any] | None = None) -> None:
        if self.terminated:
            return
        self.clear_queue(keep_reset=False)
        self.needs_keyframe = True
        # If only notices remain, a decoder boundary must still fit.
        if self.queue.full():
            self.queue.get_nowait()
        self.queue.put_nowait(StreamReset(generation, video))

    def queue_snapshot(self) -> dict[str, int]:
        return {"items": self.queue.qsize(), "bytes": max(0, int(self.queue_bytes)), "drops": self.drops}


@dataclass
class EventClient:
    username: str
    websocket: WebSocket
    ready: bool = False
    pending: list[str] = field(default_factory=list)
    send_lock: asyncio.Lock = field(default_factory=asyncio.Lock)

class MirrorSession:
    def __init__(self, device_id: str, address: str, loop: asyncio.AbstractEventLoop):
        self.device_id = device_id
        self.address = address
        self.loop = loop
        self.scrcpy: Scrcpy | None = None
        self.clients: dict[str, ClientSession] = {}
        self.running = False
        self.last_error = ""
        self.available = True
        self.video_parser = H264AnnexBParser()
        self.video_assembler: H264AccessUnitAssembler | None = None
        self.protocol_demuxer: ScrcpyProtocolDemuxer | None = None
        self.sps = b""
        self.pps = b""
        self.config_packet = b""
        self._pending_sps = b""
        self._pending_pps = b""
        self._raw_config_signature = b""
        self._raw_config_generation = 0
        self._raw_frame_sequence = 0
        self._last_published_frame_at: float | None = None
        self._last_published_frame_gap_ms: float | None = None
        self._max_published_frame_gap_ms = 0.0
        self._published_frame_count = 0
        # Numeric observations only. WebRTC viewers use a separate Go sender, so
        # these describe the gateway's mirror copy, never its per-peer send time.
        self._cadence = deque(maxlen=384)
        self._video_width = 0
        self._video_height = 0
        # 起流时设备所处的显示方向（0..3；读不到就是 None）。跟随设备转屏的基线。
        self.capture_display_rotation: int | None = None
        # Keep the newest decoder-ready keyframe so a viewer that joins after
        # startup does not have to wait for the next encoder IDR.  The stream
        # can produce its first keyframe before the HTTP start request returns.
        self._latest_raw_keyframe: bytes | None = None
        self._latest_raw_keyframe_at: float | None = None
        # References only, shared by all viewers. None means an incomplete chain.
        self._raw_tail: list[bytes] | None = None
        self._raw_tail_bytes = 0
        self._latest_legacy_keyframe: tuple[bytes, bytes] | None = None
        self.encoder = None
        self.video_options = settings_to_video_options(storage.get_settings())
        self.stream_mode = _stream_mode()
        self.effective_stream_mode = "none"
        self._startup_signal = asyncio.Event()
        self.stream_health = "idle"
        self.last_keyframe_at: int | None = None
        self.stream_started_at: int | None = None
        self.disconnect_delay: float | None = None
        self.last_client_left_at: float | None = None
        # 本次拉流成功时刻（monotonic）：供连续投屏时间上限强制停止使用。
        self.started_at: float | None = None
        self.last_adb_status: dict[str, Any] | None = None
        self.startup_timings: dict[str, float] = {}
        self._lock = asyncio.Lock()
        self._clients_lock = threading.RLock()
        self._viewer_reservations: dict[str, tuple[str, float | None]] = {}
        self._restart_in_progress = False
        self._control_send_lock = threading.Lock()
        self._video_reset_lock = asyncio.Lock()
        self._video_reset_task: asyncio.Task | None = None
        self._deferred_rtc_refresh: tuple[ClientSession, RawFallbackWait] | None = None
        self._rate_monitor_task: asyncio.Task | None = None
        self._transport_cleanup_task: asyncio.Task | None = None
        self._last_video_reset_at = 0.0
        self._video_generation_lock = threading.Lock()
        self._sync_task: asyncio.Task | None = None
        self._next_sync = 0.0
        self._video_generation = 0
        self._protocol_invalid_logged = False
        self._protocol_payload_logged = False

    def _current_video_generation(self) -> int:
        with self._video_generation_lock:
            return self._video_generation

    def _advance_video_generation(self) -> int:
        if self._sync_task:
            self._sync_task.cancel()
            self._sync_task = None
        self._next_sync = 0.0
        self._cancel_rate_monitor()
        self._deferred_rtc_refresh = None
        with self._video_generation_lock:
            self._clear_join_cache()
            self._cadence.clear()
            self._video_generation += 1
            return self._video_generation

    def _start_rate_monitor(self) -> None:
        source = self.scrcpy
        if getattr(source, "auto_rate", None) is None or self._rate_monitor_task is not None:
            return
        from .auto_rate import monitor

        # Owned by the active transport, never by a viewer WebSocket. A
        # spectator can leave while a bitrate command is being applied.
        task = self._rate_monitor_task = self.loop.create_task(monitor(self, source))

        def clear(completed):
            if self._rate_monitor_task is completed:
                self._rate_monitor_task = None

        task.add_done_callback(clear)

    def _cancel_rate_monitor(self) -> None:
        task, self._rate_monitor_task = self._rate_monitor_task, None
        if task is not None:
            task.cancel()

    def _generation_is_current(self, generation: int) -> bool:
        with self._video_generation_lock:
            return generation == self._video_generation

    def _publish_scrcpy_if_current(self, scpy: Scrcpy, generation: int) -> bool:
        """Publish a worker-created transport atomically with generation invalidation."""
        with self._video_generation_lock:
            if generation != self._video_generation:
                return False
            self.scrcpy = scpy
            return True

    def _record_scrcpy_timing(self, stage: str, elapsed_ms: float) -> None:
        """Emit redacted startup timings for diagnostics without changing state."""
        normalized_stage = str(stage or "").strip().lower()
        if not normalized_stage:
            return
        value = max(0.0, float(elapsed_ms))
        self.startup_timings[normalized_stage] = round(value, 1)
        log.info(
            "MIRROR_TIMING device=%s stage=%s elapsed_ms=%.1f",
            self.device_id,
            normalized_stage,
            value,
        )

    def _record_scrcpy_timing_for_generation(
        self,
        generation: int,
        stage: str,
        elapsed_ms: float,
    ) -> None:
        if not self._generation_is_current(generation):
            return
        self._record_scrcpy_timing(stage, elapsed_ms)

    def _video_payload(self, *, active_viewers: int | None = None):
        video = public_video_options(self.video_options)
        if self.encoder:
            video["encoder"] = dict(self.encoder)
            rate = getattr(self.scrcpy, "auto_rate", None)
            if rate is not None and active_viewers is not None:
                video["encoder"]["auto_budget"] = rate.budget_status(active_viewers)
        return video

    def snapshot(self) -> dict[str, Any]:
        lock = storage.get_lock(self.device_id)
        with self._clients_lock:
            self._purge_viewer_reservations_locked()
            clients = list(self.clients.values())
            pending_viewers = len(self._viewer_reservations)
            active_viewers = sum(not client.terminated for client in clients)
            video = (self._video_payload(active_viewers=active_viewers)
                     if self.running else public_video_options(self.video_options))
            # One ordering clock for video hello, presence and cached HTTP.
            # A fixed/idle encoder also needs to supersede older auto status.
            video.update(auto_budget_observation())
        return {
            "device_id": self.device_id,
            "running": self.running,
            "clients": len(clients),
            "viewer_count": len(clients),
            "pending_viewers": pending_viewers,
            "client_drops": sum(client.drops for client in clients),
            "queue_soft_limit": rt.get("VIDEO_QUEUE_SOFT_LIMIT", VIDEO_QUEUE_SOFT_LIMIT),
            "queue_max_bytes": rt.get("VIDEO_QUEUE_MAX_BYTES", VIDEO_QUEUE_MAX_BYTES),
            "client_queue_bytes": sum(client.queue_bytes for client in clients),
            "client_queues": {client.id: client.queue_snapshot() for client in clients},
            "last_error": self.last_error,
            "stream_mode": self.effective_stream_mode,
            "stream_health": self.stream_health,
            "config_generation": self._raw_config_generation,
            "frame_sequence": self._raw_frame_sequence,
            "published_frame_count": self._published_frame_count,
            "last_published_frame_gap_ms": self._last_published_frame_gap_ms,
            "max_published_frame_gap_ms": round(self._max_published_frame_gap_ms, 1),
            "raw_parser": self.video_assembler.stats if self.video_assembler is not None else None,
            "last_keyframe_at": self.last_keyframe_at,
            "stream_started_at": self.stream_started_at,
            "startup_timings": dict(self.startup_timings),
            "continuous_duration_seconds": (
                max(0, int(time.monotonic() - self.started_at))
                if self.running and self.started_at is not None
                else 0
            ),
            "idle_since": int(self.last_client_left_at) if self.last_client_left_at else None,
            "adb": self.last_adb_status,
            "capture_display_rotation": self.capture_display_rotation,
            "control_lock": lock,
            "video": video,
        }

    def client_snapshots(self) -> list[dict[str, Any]]:
        lock = storage.get_lock(self.device_id)
        owner = str(lock.get("username") or "") if lock else ""
        owner_client = str(lock.get("client_id") or "") if lock else ""
        with self._clients_lock:
            clients = list(self.clients.values())
        return [
            {
                "client_id": client.id,
                "username": client.username,
                "connected_at": client.connected_at,
                "drops": client.drops,
                "queue_size": client.queue.qsize(),
                "queue_bytes": client.queue_bytes,
                "needs_keyframe": client.needs_keyframe,
                # Video and control use separate sockets. Match the linked
                # control socket, retaining the legacy video-ID/user fallback.
                "has_control": bool(
                    owner == client.username and (not owner_client or owner_client in client.control_lease_ids())
                ),
            }
            for client in clients
        ]

    def _purge_viewer_reservations_locked(self, now: float | None = None) -> None:
        current = time.monotonic() if now is None else now
        expired = [
            token
            for token, (_username, expires_at) in self._viewer_reservations.items()
            if expires_at is not None and expires_at <= current
        ]
        for token in expired:
            self._viewer_reservations.pop(token, None)
        if expired:
            if self.running and not self.clients and not self._viewer_reservations:
                self.last_client_left_at = current
            self._recheck_rtc_refresh_after_viewer_change_locked()

    def reserve_viewer(self, username: str, ttl_seconds: float | None = None) -> str:
        with self._clients_lock:
            if self._restart_in_progress:
                return ""
            token = uuid.uuid4().hex
            expires_at = None if ttl_seconds is None else time.monotonic() + max(0.1, float(ttl_seconds))
            self._purge_viewer_reservations_locked()
            self._viewer_reservations[token] = (str(username or ""), expires_at)
            self.last_client_left_at = None
        return token

    def refresh_viewer_reservation(
        self,
        token: str,
        username: str,
        ttl_seconds: float = VIEWER_RESERVATION_TTL,
    ) -> bool:
        normalized = str(token or "").strip()
        owner = str(username or "")
        if not normalized:
            return False
        with self._clients_lock:
            self._purge_viewer_reservations_locked()
            reservation = self._viewer_reservations.get(normalized)
            if reservation is None or reservation[0] != owner:
                return False
            self._viewer_reservations[normalized] = (
                owner,
                time.monotonic() + max(0.1, float(ttl_seconds)),
            )
            return True

    def release_viewer_reservation(self, token: str, username: str = "") -> bool:
        normalized = str(token or "").strip()
        if not normalized:
            return False
        with self._clients_lock:
            self._purge_viewer_reservations_locked()
            reservation = self._viewer_reservations.get(normalized)
            if reservation is None or (username and reservation[0] != username):
                return False
            self._viewer_reservations.pop(normalized, None)
            if self.running and not self.clients and not self._viewer_reservations:
                self.last_client_left_at = time.monotonic()
            self._recheck_rtc_refresh_after_viewer_change_locked()
            return True

    def _consume_viewer_reservation_locked(self, token: str, username: str) -> bool:
        normalized = str(token or "").strip()
        owner = str(username or "")
        self._purge_viewer_reservations_locked()
        if normalized:
            reservation = self._viewer_reservations.get(normalized)
            if reservation is None or reservation[0] != owner:
                return False
            self._viewer_reservations.pop(normalized, None)
            return True
        # A tokenless reconnect may belong to another tab using the same
        # account, so it must not consume an explicit start reservation.
        return False

    def _single_client_reset_allowed_locked(self) -> bool:
        self._purge_viewer_reservations_locked()
        return len(self.clients) == 1 and not self._viewer_reservations

    def single_client_reset_allowed(self) -> bool:
        with self._clients_lock:
            return self._single_client_reset_allowed_locked()

    def has_clients_or_reservations(self) -> bool:
        with self._clients_lock:
            self._purge_viewer_reservations_locked()
            return bool(self.clients or self._viewer_reservations)

    async def start(
        self,
        options: dict[str, Any] | None = None,
        force_restart: bool = False,
        reservation_token: str | None = None,
    ) -> bool:
        if not options:
            stored = await asyncio.to_thread(storage.get_settings)
            options = settings_to_video_options(stored)
        target_options = public_video_options(options)
        async with self._lock:
            return await self._start_locked(target_options, force_restart, reservation_token=reservation_token)

    async def apply_video_options(self, options: dict[str, Any], client_id: str, username: str) -> dict[str, Any]:
        """Apply a live quality change only when it cannot disrupt another viewer."""
        target_options = public_video_options(options)
        normalized_client_id = str(client_id or "").strip()
        normalized_username = str(username or "")
        async with self._lock:
            running = self.running
            current_options = public_video_options(self.video_options)
            restart_required = running and signature(current_options) != signature(target_options)
            with self._clients_lock:
                self._purge_viewer_reservations_locked()
                client_count = len(self.clients)
                pending_count = len(self._viewer_reservations)
                viewer_count = client_count + pending_count
                requester = self.clients.get(normalized_client_id) if normalized_client_id else None
                requester_is_only_viewer = (
                    client_count == 1
                    and pending_count == 0
                    and requester is not None
                    and requester.username == normalized_username
                )
                safe_to_restart = viewer_count == 0 or requester_is_only_viewer
                deferred = bool(restart_required and not safe_to_restart)
                if restart_required and safe_to_restart:
                    # Reservation and WebSocket registration check this flag,
                    # closing the snapshot-to-restart race without holding a
                    # synchronous lock across ADB and scrcpy awaits.
                    self._restart_in_progress = True
            if deferred:
                log.info(
                    "MIRROR_QUALITY_DEFERRED device=%s user=%s clients=%s pending=%s",
                    self.device_id,
                    normalized_username,
                    client_count,
                    pending_count,
                )
                return {
                    "ok": True,
                    "running": running,
                    "restart_required": restart_required,
                    "restarted": False,
                    "deferred": True,
                    "viewer_count": viewer_count,
                    "effective": current_options,
                }
            if not running:
                return {
                    "ok": True,
                    "running": False,
                    "restart_required": False,
                    "restarted": False,
                    "deferred": False,
                    "viewer_count": viewer_count,
                    "effective": target_options,
                }
            try:
                ok = await self._start_locked(target_options, restart_required)
            finally:
                if restart_required:
                    with self._clients_lock:
                        self._restart_in_progress = False
            return {
                "ok": ok,
                "running": self.running,
                "restart_required": restart_required,
                "restarted": bool(ok and restart_required),
                "deferred": False,
                "viewer_count": viewer_count,
                "effective": target_options if ok else current_options,
            }

    async def _start_locked(
        self,
        target_options: dict[str, Any],
        force_restart: bool,
        reservation_token: str | None = None,
    ) -> bool:
        if not self.available:
            self.running = False
            self.last_error = "device unavailable"
            return False
        if self.running:
            if signature(self.video_options) == signature(target_options) and not force_restart:
                self.video_options = target_options
                log.info("MIRROR_ALREADY_RUNNING device=%s mode=%s", self.device_id, self.effective_stream_mode)
                return True
            if not force_restart:
                with self._clients_lock:
                    self._purge_viewer_reservations_locked()
                    # 观看端可能还没注册 WebSocket（并发的第二次 mirror/start），
                    # 预约令牌仍能证明「已经有人在看」，此时必须保持共享流。
                    other_viewers = any(
                        token != reservation_token for token in self._viewer_reservations
                    )
                    idle = not self.clients and not other_viewers
                    # A thumbnail-only stream may be running at 1 fps. The
                    # first full viewer must not inherit that capture rate.
                    promote_grid = (
                        not other_viewers
                        and reservation_token in self._viewer_reservations
                        and self.video_options.get("profile") == "grid"
                        and target_options.get("profile") != "grid"
                        and all(client.grid_view for client in self.clients.values())
                    )
                if not idle and not promote_grid:
                    log.info(
                        "MIRROR_JOIN_RUNNING device=%s clients=%s pending=%s mode=%s",
                        self.device_id,
                        len(self.clients),
                        len(self._viewer_reservations),
                        self.effective_stream_mode,
                    )
                    return True
                # Idle or grid-only. Existing tiles receive a stream_reset.
                log.info("MIRROR_RESTART_FOR_OPTIONS device=%s mode=%s", self.device_id, self.effective_stream_mode)
                force_restart = True
            self._advance_video_generation()
            scpy = self.scrcpy
            self.scrcpy = None
            self.running = False
            if self._video_reset_task and not self._video_reset_task.done():
                self._video_reset_task.cancel()
            self._video_reset_task = None
            if scpy:
                await self._stop_scrcpy_bounded(scpy, "restart")
        await self._await_transport_cleanup_bounded("start")
        self.last_client_left_at = None
        adb_status = await adb_monitor.ensure_connected(
            {"id": self.device_id, "address": self.address, "enabled": True}, capture=True
        )
        self.last_adb_status = adb_status
        if not adb_status.get("ok"):
            self.running = False
            self.stream_health = "adb_failed"
            self.last_error = adb_status.get("detail") or f"ADB {adb_status.get('state', 'unknown')}"
            log.warning("MIRROR_ADB_FAILED device=%s state=%s detail=%s", self.device_id, adb_status.get("state"), self.last_error)
            return False
        self.video_options = target_options
        bit_rate = int(target_options["video_bit_rate"])
        max_size = int(target_options["max_size"])
        max_fps = int(target_options["max_fps"])
        mode = str(target_options.get("scrcpy_stream_mode") or _stream_mode()).strip().lower()
        if mode not in ("raw", "protocol", "legacy"):
            mode = "raw"
        enabled_modes = await asyncio.to_thread(storage.get_setting, "scrcpy_enabled_stream_modes", "raw")
        mode = stream_mode_or_default(mode, enabled_stream_modes_value(enabled_modes))
        report = adb_status.get("codec") if adb_monitor.codec_probe and adb_status.get("address") == self.address else None
        options = await asyncio.to_thread(rt.encoder_options, self.device_id)
        # Freeze the transport and protocol together for this generation, including ADB retries.
        use_webrtc = mode == "raw" and RTCBridge.configured(self.address or self.device_id, options.get("webrtc"))
        version = "5.1" if use_webrtc else rt.get("SCRCPY_SERVER_VERSION", SCRCPY_SERVER_VERSION)
        bit_rate = min(bit_rate, round(options["max_mbps"] * 1000000))
        selected = resolve_encoder(report, bit_rate, options["SCRCPY_BITRATE_MODE"])
        requested_size, requested_fps = max_size, max_fps
        limit_source = "encoder" if selected["bitrate"] < bit_rate else (
            options["limit_source"] if bit_rate < target_options["video_bit_rate"] else "preset"
        )
        startup_wait = rt.get("SCRCPY_STREAM_START_RESPONSE_TIMEOUT", STREAM_START_RESPONSE_TIMEOUT)
        attempts = [selected]
        if selected["name"]:
            # Vendor declarations may be wrong. Retry without forcing encoder or mode.
            attempts.append(resolve_encoder(None, selected["bitrate"], "auto"))
        last_error = ""
        for attempt, encoder in enumerate(attempts):
            if selected["name"]:
                max_size, max_fps = supported_limits(report, requested_size, requested_fps, retry=bool(attempt))
            encoder.update(
                max_size=max_size, max_fps=max_fps, limit_source=limit_source,
                auto_rate=options.get("auto_rate", False),
                interval=options["SCRCPY_I_FRAME_INTERVAL"],
                low_latency=options["SCRCPY_LOW_LATENCY_ENCODER_HINTS"],
            )
            if encoder["auto_rate"]:
                encoder["uplink_mbps"] = options["SG_AUTO_UPLINK_MBPS"]
                encoder["rate_policy"] = options["SG_AUTO_RATE_POLICY"]
                # The maximum attainable share is the entire single-viewer
                # budget. Start there instead of overshooting on the first IDR.
                budget = round(encoder["uplink_mbps"] * 800_000)
                if budget < encoder["bitrate"]:
                    encoder.update(bitrate=budget, limit_source="network")
            if (max_size, max_fps) != (requested_size, requested_fps):
                encoder["size_reason"] = "retry" if attempt else "probe"
                log.warning(
                    "MIRROR_ENCODER_LIMIT device=%s requested=%s@%s effective=%s@%s reason=%s",
                    self.device_id, requested_size, requested_fps, max_size, max_fps, encoder["size_reason"],
                )
            self.encoder = encoder
            bit_rate = encoder["bitrate"]
            log.info(
                "MIRROR_START device=%s address=%s mode=%s bitrate=%s max_size=%s max_fps=%s",
                self.device_id,
                self.address,
                mode,
                bit_rate,
                max_size,
                max_fps,
            )
            self._reset_video_state(mode, version)
            generation = self._current_video_generation()
            start_task = asyncio.create_task(
                asyncio.to_thread(self._start_scrcpy, bit_rate, max_size, max_fps, mode, generation, encoder,
                                  version=version, use_webrtc=use_webrtc)
            )
            try:
                ok = await asyncio.shield(start_task)
                if not self._generation_is_current(generation):
                    return False
                self.running = ok
                if ok:
                    bridge = getattr(self.scrcpy, "rtc", None)
                    if isinstance(bridge, RTCBridge) and bridge.host and self.scrcpy.supports_sync_frame:
                        bridge.host.on_sync(self.loop, lambda: self._gateway_sync(generation, bridge))
                    self._start_rate_monitor()
                if ok and getattr(self.scrcpy, "short_gop_active", False) is True:
                    encoder["short_gop"] = True
                    # Only a reserved first viewer has a browser ready to finish
                    # negotiation. Leave stream_health to the first real frame.
                    if reservation_token and not force_restart and not adb_monitor.rotation_interval and not self.clients:
                        self.last_error = ""
                        self.started_at = time.monotonic()
                        self.stream_started_at = int(time.time())
                        self.capture_display_rotation = None
                        log.info("MIRROR_TRANSPORT_READY device=%s mode=%s", self.device_id, mode)
                        return True
                healthy = (
                    await self._wait_for_stream_health(mode, timeout=startup_wait)
                    if ok
                    else False
                )
            except asyncio.CancelledError:
                await self._cleanup_cancelled_start(start_task)
                raise
            if ok:
                if healthy or mode == "legacy":
                    self.last_error = ""
                    self.started_at = time.monotonic()
                    self.stream_started_at = int(time.time())
                    # Only the opt-in encoder workaround needs an ADB baseline.
                    self.capture_display_rotation = None
                    if adb_monitor.rotation_interval > 0:
                        self.capture_display_rotation = await asyncio.to_thread(
                            read_capture_display_rotation, self.address
                        )
                    log.info(
                        "MIRROR_HEALTHY device=%s mode=%s last_keyframe_at=%s display_rotation=%s",
                        self.device_id,
                        mode,
                        self.last_keyframe_at,
                        self.capture_display_rotation,
                    )
                    self._reprime_clients_after_restart(force_restart)
                    return True
                # The transport is usable even when the first keyframe has
                # not arrived during the short HTTP warm-up window.  Keep the
                # stream alive and let the video WebSocket/Raw v2 watchdog
                # finish startup; returning here prevents the UI from waiting
                # on an HTTP request that cannot make progress by itself.
                if self.running and self.scrcpy and self.stream_health not in {"failed", "adb_failed"}:
                    self.stream_health = "warming"
                    self.last_error = ""
                    self.started_at = time.monotonic()
                    self.stream_started_at = int(time.time())
                    log.warning(
                        "MIRROR_WARMING device=%s mode=%s health=%s timeout=%.2fs",
                        self.device_id,
                        mode,
                        self.stream_health,
                        startup_wait,
                    )
                    self._reprime_clients_after_restart(force_restart)
                    return True
                last_error = f"{mode} stream did not become healthy"
                log.warning("MIRROR_STREAM_UNHEALTHY device=%s mode=%s health=%s last_error=%s", self.device_id, mode, self.stream_health, self.last_error)
                await self._stop_scrcpy_only()
            else:
                last_error = self.last_error or f"failed to start scrcpy in {mode} mode"
                log.warning("MIRROR_START_FAILED device=%s mode=%s error=%s", self.device_id, mode, last_error)
        self.running = False
        self.stream_health = "failed"
        self._startup_signal.set()
        self.started_at = None
        self.stream_started_at = None
        self.last_error = last_error or "failed to start scrcpy"
        log.error("MIRROR_FAILED device=%s error=%s", self.device_id, self.last_error)
        return False

    async def _await_transport_cleanup_bounded(self, operation: str) -> bool:
        """Wait for transport cleanup without holding the lifecycle lock forever."""
        cleanup_task = self._transport_cleanup_task
        if cleanup_task is None or cleanup_task.done() or cleanup_task is asyncio.current_task():
            return True
        deadline = time.monotonic() + MIRROR_CANCEL_CLEANUP_TIMEOUT_SECONDS
        while not cleanup_task.done():
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                log.warning(
                    "MIRROR_TRANSPORT_CLEANUP_TIMEOUT device=%s operation=%s",
                    self.device_id,
                    operation,
                )
                self._detach_background_cleanup(cleanup_task, f"transport_{operation}")
                return False
            try:
                await asyncio.wait_for(asyncio.shield(cleanup_task), timeout=remaining)
            except asyncio.TimeoutError:
                log.warning(
                    "MIRROR_TRANSPORT_CLEANUP_TIMEOUT device=%s operation=%s",
                    self.device_id,
                    operation,
                )
                self._detach_background_cleanup(cleanup_task, f"transport_{operation}")
                return False
            except asyncio.CancelledError:
                self._detach_background_cleanup(cleanup_task, f"transport_{operation}")
                raise
        try:
            cleanup_task.result()
        except asyncio.CancelledError:
            return False
        except Exception:
            log.exception(
                "MIRROR_TRANSPORT_CLEANUP_FAILED device=%s operation=%s",
                self.device_id,
                operation,
            )
            return False
        return True

    async def _cleanup_cancelled_start(self, start_task: asyncio.Task) -> None:
        # Cancelling asyncio.to_thread() does not stop its worker. Invalidate
        # the generation before waiting so late callbacks cannot publish into
        # a new stream, then wait only within a bounded cleanup budget.
        deadline = time.monotonic() + MIRROR_CANCEL_CLEANUP_TIMEOUT_SECONDS
        self._advance_video_generation()
        if self._video_reset_task and not self._video_reset_task.done():
            self._video_reset_task.cancel()
        self._video_reset_task = None
        scpy = self.scrcpy
        self.scrcpy = None
        self.running = False
        self.stream_health = "stopped"
        self.started_at = None
        self.stream_started_at = None
        self.last_error = "mirror start cancelled"

        while not start_task.done():
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                log.warning("MIRROR_CANCELLED_START_TIMEOUT device=%s", self.device_id)
                break
            try:
                await asyncio.wait_for(asyncio.shield(start_task), timeout=remaining)
            except asyncio.CancelledError:
                continue
            except asyncio.TimeoutError:
                log.warning("MIRROR_CANCELLED_START_TIMEOUT device=%s", self.device_id)
                break
            except Exception:
                break
        if start_task.done():
            try:
                start_task.result()
            except asyncio.CancelledError:
                pass
            except Exception:
                log.exception("MIRROR_CANCELLED_START_WORKER_FAILED device=%s", self.device_id)
        else:
            self._detach_background_cleanup(start_task, "start")

        # A test double or an older worker may have published a transport just
        # before returning. Detach it as well; the real worker is generation
        # guarded below and will stop its own stale transport.
        late_scpy = self.scrcpy
        self.scrcpy = None
        if late_scpy is not None:
            scpy = late_scpy
        if scpy is None:
            return

        stop_task = asyncio.create_task(asyncio.to_thread(scpy.scrcpy_stop))
        while not stop_task.done():
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                log.warning("MIRROR_CANCELLED_START_CLEANUP_TIMEOUT device=%s", self.device_id)
                self._detach_background_cleanup(stop_task, "stop")
                return
            try:
                await asyncio.wait_for(asyncio.shield(stop_task), timeout=remaining)
            except asyncio.CancelledError:
                continue
            except asyncio.TimeoutError:
                log.warning("MIRROR_CANCELLED_START_CLEANUP_TIMEOUT device=%s", self.device_id)
                self._detach_background_cleanup(stop_task, "stop")
                return
            except Exception:
                break
        try:
            stop_task.result()
        except asyncio.CancelledError:
            pass
        except Exception:
            log.exception("MIRROR_CANCELLED_START_CLEANUP_FAILED device=%s", self.device_id)

    def _detach_background_cleanup(self, task: asyncio.Task, operation: str) -> None:
        def finish(completed: asyncio.Task) -> None:
            try:
                completed.result()
            except asyncio.CancelledError:
                pass
            except Exception:
                log.exception(
                    "MIRROR_BACKGROUND_CLEANUP_FAILED device=%s operation=%s",
                    self.device_id,
                    operation,
                )

        task.add_done_callback(finish)

    async def _stop_scrcpy_bounded(self, scpy: Scrcpy | None, operation: str) -> bool:
        """Stop a scrcpy transport without allowing a blocking worker to stall lifecycle work."""
        if scpy is None:
            return True
        stop_task = asyncio.create_task(asyncio.to_thread(scpy.scrcpy_stop))
        deadline = time.monotonic() + MIRROR_CANCEL_CLEANUP_TIMEOUT_SECONDS
        while not stop_task.done():
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                log.warning(
                    "MIRROR_SCRCPY_STOP_TIMEOUT device=%s operation=%s",
                    self.device_id,
                    operation,
                )
                self._detach_background_cleanup(stop_task, operation)
                return False
            try:
                await asyncio.wait_for(asyncio.shield(stop_task), timeout=remaining)
            except asyncio.TimeoutError:
                log.warning(
                    "MIRROR_SCRCPY_STOP_TIMEOUT device=%s operation=%s",
                    self.device_id,
                    operation,
                )
                self._detach_background_cleanup(stop_task, operation)
                return False
            except asyncio.CancelledError:
                self._detach_background_cleanup(stop_task, operation)
                raise
            except Exception:
                log.exception(
                    "MIRROR_SCRCPY_STOP_FAILED device=%s operation=%s",
                    self.device_id,
                    operation,
                )
                raise
        try:
            stop_task.result()
        except asyncio.CancelledError:
            return False
        except Exception:
            log.exception(
                "MIRROR_SCRCPY_STOP_FAILED device=%s operation=%s",
                self.device_id,
                operation,
            )
            raise
        return True

    def _start_scrcpy(
        self,
        bit_rate: int,
        max_size: int,
        max_fps: int,
        mode: str,
        expected_generation: int | None = None,
        encoder: dict | None = None,
        *,
        version: str = SCRCPY_SERVER_VERSION,
        use_webrtc: bool | None = None,
    ) -> bool:
        scpy = Scrcpy()
        scpy.server_version = version
        scpy.webrtc_override = use_webrtc
        if encoder:
            if encoder.get("auto_rate"):
                from .auto_rate import AutoRate
                scpy.auto_rate = AutoRate(
                    bit_rate, encoder["limit_source"], encoder["uplink_mbps"], policy=encoder["rate_policy"],
                )
            scpy.encoder_name = encoder["name"]
            if "interval" in encoder:
                scpy.frame_interval = encoder["interval"]
                scpy.low_latency = encoder["low_latency"]
            scpy.bitrate_mode = encoder["mode"]
        scpy.device_id = self.device_id
        scpy.device_address = self.address
        generation = self._current_video_generation() if expected_generation is None else expected_generation
        ok = scpy.scrcpy_start(
            lambda data: self.publish_video(data, generation),
            bit_rate,
            max_size,
            max_fps,
            stream_mode=mode,
            stream_exit_callback=lambda reason: self._on_stream_transport_closed(generation, scpy, reason),
            timing_callback=lambda stage, elapsed: self._record_scrcpy_timing_for_generation(
                generation,
                stage,
                elapsed,
            ),
        )
        if not self._generation_is_current(generation):
            if ok:
                try:
                    scpy.scrcpy_stop()
                except Exception:
                    log.exception("MIRROR_STALE_START_STOP_FAILED device=%s", self.device_id)
            return False
        if ok and scpy.unexpected_exit_reason:
            if self._generation_is_current(generation):
                self.last_error = scpy.unexpected_exit_reason
            scpy.scrcpy_stop()
            return False
        if ok and self._publish_scrcpy_if_current(scpy, generation):
            return True
        if ok:
            # The start worker finished after cancellation/restart.  It owns
            # this stale transport and stops it without publishing state.
            try:
                scpy.scrcpy_stop()
            except Exception:
                log.exception("MIRROR_STALE_START_STOP_FAILED device=%s", self.device_id)
            return False
        else:
            self.last_error = scpy.last_error or f"failed to start scrcpy in {mode} mode"
        return ok

    def _on_stream_transport_closed(self, generation: int, scrcpy: Scrcpy, reason: str) -> None:
        self.loop.call_soon_threadsafe(self._handle_stream_transport_closed, generation, scrcpy, reason)

    def _handle_stream_transport_closed(self, generation: int, scrcpy: Scrcpy, reason: str) -> None:
        if not self._generation_is_current(generation) or self.scrcpy is not scrcpy:
            return
        self.running = False
        self.scrcpy = None
        self.stream_health = "failed"
        self._startup_signal.set()
        self.started_at = None
        self.stream_started_at = None
        self.last_error = reason or "video stream ended"
        failed_generation = self._advance_video_generation()
        if self._video_reset_task and not self._video_reset_task.done():
            self._video_reset_task.cancel()
        self._video_reset_task = None
        with self._clients_lock:
            clients = list(self.clients.values())
        for client in clients:
            client.clear_queue(keep_reset=False)
            client.needs_keyframe = True
            if client.queue.full():
                client.queue.get_nowait()
            client.queue.put_nowait(None)
        log.warning("MIRROR_TRANSPORT_CLOSED device=%s error=%s", self.device_id, self.last_error)
        task = self.loop.create_task(self._finalize_stream_transport_failure(scrcpy, failed_generation))
        self._transport_cleanup_task = task

        def clear_cleanup(completed: asyncio.Task) -> None:
            if self._transport_cleanup_task is completed:
                self._transport_cleanup_task = None

        task.add_done_callback(clear_cleanup)

    async def _finalize_stream_transport_failure(self, scrcpy: Scrcpy, failed_generation: int) -> None:
        await self._stop_scrcpy_bounded(scrcpy, "transport_failure")
        if not self._generation_is_current(failed_generation) or self.running:
            return
        await _mirror_manager().broadcast(
            {
                "type": "mirror_status",
                "device_id": self.device_id,
                "running": False,
                "session": self.snapshot(),
                "reason": "transport_closed",
            }
        )

    def join_cache_bytes(self) -> int:
        return (len(self._latest_raw_keyframe or b"") + self._raw_tail_bytes
                + sum(map(len, self._latest_legacy_keyframe or ())))

    def _clear_join_cache(self) -> None:
        self._latest_raw_keyframe = None
        self._latest_raw_keyframe_at = None
        self._raw_tail = None
        self._raw_tail_bytes = 0
        self._latest_legacy_keyframe = None

    def _reset_video_state(self, mode: str, version: str = SCRCPY_SERVER_VERSION) -> None:
        self.video_parser = H264AnnexBParser()
        self.video_assembler = H264AccessUnitAssembler() if mode == "raw" else None
        if self.video_assembler is not None:
            # The forward dummy byte has already been consumed by Scrcpy.
            self.protocol_demuxer = ScrcpyProtocolDemuxer(
                max_packet_size=self.video_assembler.max_access_unit_bytes, frames_only=True,
                version=version,
            )
        else:
            self.protocol_demuxer = (
                ScrcpyProtocolDemuxer(version=version) if mode == "protocol" else None
            )
        self.sps = b""
        self.pps = b""
        self.config_packet = b""
        self._pending_sps = b""
        self._pending_pps = b""
        self._raw_config_signature = b""
        self._raw_config_generation = 0
        self._raw_frame_sequence = 0
        self._last_published_frame_at = None
        self._last_published_frame_gap_ms = None
        self._max_published_frame_gap_ms = 0.0
        self._published_frame_count = 0
        self.startup_timings = {}
        self._video_width = 0
        self._video_height = 0
        generation = self._advance_video_generation()
        self._last_video_reset_at = 0.0
        if self._video_reset_task and not self._video_reset_task.done():
            self._video_reset_task.cancel()
        self._video_reset_task = None
        self._startup_signal.clear()
        self.stream_health = "starting"
        self.effective_stream_mode = mode
        self.last_keyframe_at = None
        self.started_at = None
        self.stream_started_at = None
        self._protocol_invalid_logged = False
        self._protocol_payload_logged = False
        if self.clients:
            video = self._video_payload()
            # This is the old source's teardown, not an active budget. Let a
            # reset clear it even while the presence socket is disconnected.
            video.update(auto_budget_observation())
            for client in self.clients.values():
                client.rtc_active = False
                client.raw_after_rtc = False
                client.raw_fallback_wait = None
                client.push_stream_reset(generation, video)

    async def _wait_for_stream_health(self, mode: str, timeout: float | None = None) -> bool:
        # Publication and transport-close callbacks run on the event loop.
        # An already published keyframe also satisfies a late waiter.
        wait = STREAM_HEALTH_TIMEOUT if timeout is None else max(0.1, float(timeout))
        if self.running and not self._startup_signal.is_set():
            try:
                await asyncio.wait_for(self._startup_signal.wait(), timeout=wait)
            except asyncio.TimeoutError:
                pass
        return bool(self.running and self.stream_health == "healthy" and self.last_keyframe_at and self.codec_config())

    async def _stop_scrcpy_only(self) -> None:
        self._cancel_rate_monitor()
        scpy = self.scrcpy
        self.scrcpy = None
        self.running = False
        if scpy:
            await self._stop_scrcpy_bounded(scpy, "start_failure")

    async def _stop_locked(self, reason: str = "stream stopped by administrator") -> bool:
        await self._await_transport_cleanup_bounded("stop")
        log.info("MIRROR_STOP device=%s mode=%s", self.device_id, self.effective_stream_mode)
        self._advance_video_generation()
        scpy = self.scrcpy
        self.scrcpy = None
        self.running = False
        with self._clients_lock:
            self._viewer_reservations.clear()
        if self._video_reset_task and not self._video_reset_task.done():
            self._video_reset_task.cancel()
        self._video_reset_task = None
        if scpy:
            await self._stop_scrcpy_bounded(scpy, "stop")
        self.stream_health = "stopped"
        self.started_at = None
        self.stream_started_at = None
        self.last_client_left_at = None
        release_control_lock(self.device_id, "", force=True)
        with self._clients_lock:
            for client in self.clients.values():
                client.terminate(4410, reason)
                client.needs_keyframe = True
        return True

    async def stop(self, reason: str = "stream stopped by administrator") -> bool:
        async with self._lock:
            self._cancel_record_session("stream_stopped")
            return await self._stop_locked(reason)

    async def stop_if_no_clients(self) -> bool:
        async with self._lock:
            if not self.running or self.has_clients_or_reservations():
                return False
            self._cancel_record_session("stream_stopped")
            return await self._stop_locked()

    def _cancel_record_session(self, reason: str) -> None:
        """设备停流时终止该设备上的「多端投屏记录」并通知参与者（内存态，不落盘）。"""
        try:
            from .mirror_record import record_registry

            record_registry.cancel_for_device(self.device_id, reason)
        except Exception:  # noqa: BLE001 - 清理失败不能掩盖停流本身
            log.exception("MIRROR_RECORD_CANCEL_FAILED device=%s reason=%s", self.device_id, reason)

    async def restart(self) -> bool:
        await self.stop()
        return await self.start(self.video_options, force_restart=True)

    def codec_config(self) -> bytes:
        if self.config_packet:
            return self.config_packet
        return self.sps + self.pps if self.sps and self.pps else b""

    def publish_video(self, data: bytes, generation: int | None = None) -> None:
        if generation is not None and not self._generation_is_current(generation):
            return
        demuxer, assembler = self.protocol_demuxer, self.video_assembler
        if demuxer is not None:
            for packet in demuxer.feed(data):
                if generation is not None and not self._generation_is_current(generation):
                    return
                received_at = time.monotonic()
                if assembler is None:
                    self._process_packet(packet, generation, received_at=received_at)
                    continue
                # A scrcpy packet ends at a codec output boundary, unlike a
                # TCP read. Flush there even when no later frame will arrive.
                # SPS/PPS without a picture stay pending until the first IDR.
                units = assembler.feed(normalize_h264_payload(packet.payload))
                units.extend(assembler.flush())
                for access_unit in units:
                    self._process_access_unit(access_unit, generation, received_at=received_at,
                                              pts_us=packet.pts if len(units) == 1 and not packet.config else None)
            return
        for nal in self.video_parser.feed(data):
            self._process_nal(nal, generation)

    def _process_packet(self, packet: ScrcpyPacket, generation: int | None = None,
                        *, received_at: float | None = None) -> None:
        packet_width = int(getattr(packet, "width", 0) or 0)
        packet_height = int(getattr(packet, "height", 0) or 0)
        if 0 < packet_width <= 0xFFFF and 0 < packet_height <= 0xFFFF:
            self._video_width = packet_width
            self._video_height = packet_height
        payload = normalize_h264_payload(packet.payload)
        if packet.config:
            if not is_annexb(payload):
                self._log_invalid_protocol_payload("config", payload)
                return
            nal_types = annexb_nal_types(payload)
            if H264_NAL_SPS not in nal_types or H264_NAL_PPS not in nal_types:
                self.config_packet = b""
                self.stream_health = "config"
                self.last_error = "protocol codec config is missing SPS or PPS"
                log.warning("VIDEO_CONFIG_INCOMPLETE device=%s types=%s bytes=%s", self.device_id, nal_types, len(payload))
                return
            self.config_packet = payload
            self.stream_health = "config"
            log.info(
                "VIDEO_CONFIG_PACKET device=%s mode=%s bytes=%s normalized=%s types=%s head=%s",
                self.device_id,
                self.effective_stream_mode,
                len(payload),
                len(payload) != len(packet.payload) or payload[:16] != packet.payload[:16],
                annexb_nal_types(payload),
                payload[:16].hex(),
            )
            return
        if not is_annexb(payload):
            self._log_invalid_protocol_payload("frame", payload)
            return
        nal_types = annexb_nal_types(payload)
        has_idr = H264_NAL_IDR in nal_types
        config = self.codec_config() if has_idr else b""
        keyframe = has_idr and bool(config)
        if not self._protocol_payload_logged:
            self._protocol_payload_logged = True
            log.info(
                "VIDEO_PROTOCOL_PAYLOAD device=%s mode=%s bytes=%s normalized=%s keyflag=%s types=%s head=%s",
                self.device_id,
                self.effective_stream_mode,
                len(payload),
                len(payload) != len(packet.payload) or payload[:16] != packet.payload[:16],
                packet.keyframe,
                nal_types,
                payload[:16].hex(),
            )
        if packet.keyframe and nal_types and not has_idr:
            log.debug(
                "VIDEO_PROTOCOL_KEYFLAG_WITHOUT_IDR device=%s types=%s bytes=%s",
                self.device_id,
                nal_types,
                len(payload),
            )
        discontinuity = False
        payload_to_send = payload
        if keyframe:
            if config != self._raw_config_signature:
                self._raw_config_signature = config
                self._raw_config_generation = (self._raw_config_generation + 1) & 0xFFFFFFFF or 1
                discontinuity = True
            payload_to_send = config + payload
            self.last_keyframe_at = int(time.time())
            self.stream_health = "healthy"
        self.loop.call_soon_threadsafe(
            lambda: self.publish_access_unit(
                payload_to_send,
                received_at=received_at,
                pts_us=packet.pts,
                keyframe=keyframe,
                contains_config=bool(config),
                discontinuity=discontinuity,
                generation=generation,
                width=self._video_width,
                height=self._video_height,
            )
        )

    def _process_access_unit(self, access_unit: H264AccessUnit, generation: int | None = None,
                             *, received_at: float | None = None, pts_us: int | None = None) -> None:
        payload = access_unit.payload
        contains_sps = False
        contains_pps = False
        for nal in annexb_nal_units(payload):
            ntype = nal_type(nal)
            if ntype == H264_NAL_SPS:
                self._pending_sps = nal
                contains_sps = True
            elif ntype == H264_NAL_PPS:
                self._pending_pps = nal
                contains_pps = True
        contains_config = access_unit.contains_config or contains_sps or contains_pps
        discontinuity = False
        if contains_config:
            self.stream_health = "waiting_keyframe" if access_unit.keyframe else "waiting_config"
        config = b""
        if access_unit.keyframe and self._pending_sps and self._pending_pps:
            config = self._pending_sps + self._pending_pps
            if config != self._raw_config_signature:
                self._raw_config_signature = config
                self._raw_config_generation = (self._raw_config_generation + 1) & 0xFFFFFFFF or 1
                discontinuity = True
            self.sps = self._pending_sps
            self.pps = self._pending_pps
            self.config_packet = b""
        elif access_unit.keyframe:
            config = self.codec_config()
        if access_unit.keyframe and config and not contains_config:
            payload = config + payload
            contains_config = True
        if access_unit.keyframe and config:
            self.last_keyframe_at = int(time.time())
            self.stream_health = "healthy"
        elif not self.codec_config():
            self.stream_health = "waiting_config"
        elif not self.last_keyframe_at:
            self.stream_health = "waiting_keyframe"
        self.loop.call_soon_threadsafe(
            lambda: self.publish_access_unit(
                payload,
                received_at=received_at,
                pts_us=pts_us,
                keyframe=access_unit.keyframe and bool(config),
                contains_config=contains_config,
                discontinuity=discontinuity,
                generation=generation,
                width=self._video_width,
                height=self._video_height,
            )
        )

    def _log_invalid_protocol_payload(self, kind: str, payload: bytes) -> None:
        self.stream_health = "invalid_h264"
        self.last_error = f"protocol {kind} payload is not Annex-B H264"
        if self._protocol_invalid_logged:
            return
        self._protocol_invalid_logged = True
        log.warning(
            "VIDEO_PROTOCOL_INVALID device=%s kind=%s bytes=%s head=%s",
            self.device_id,
            kind,
            len(payload),
            payload[:16].hex(),
        )

    def _process_nal(self, nal: bytes, generation: int | None = None) -> None:
        ntype = nal_type(nal)
        if ntype == H264_NAL_SPS:
            self.sps = nal
            self.stream_health = "config"
            log.info("VIDEO_SPS device=%s mode=%s bytes=%s", self.device_id, self.effective_stream_mode, len(nal))
        elif ntype == H264_NAL_PPS:
            self.pps = nal
            self.stream_health = "config"
            log.info("VIDEO_PPS device=%s mode=%s bytes=%s", self.device_id, self.effective_stream_mode, len(nal))
        first_idr = ntype == H264_NAL_IDR and is_first_vcl_nal(nal)
        config = self.codec_config() if first_idr else b""
        keyframe = first_idr and bool(config)
        if keyframe:
            self.last_keyframe_at = int(time.time())
            self.stream_health = "healthy"
        if first_idr:
            log.info("VIDEO_IDR device=%s mode=%s bytes=%s config_bytes=%s", self.device_id, self.effective_stream_mode, len(nal), len(config))
        self.loop.call_soon_threadsafe(self.publish_nal, nal, keyframe, config, generation)

    def publish_nal(self, nal: bytes, keyframe: bool, config: bytes, generation: int | None = None) -> None:
        if generation is not None and not self._generation_is_current(generation):
            return
        if keyframe and config:
            # Legacy Annex-B clients need both codec configuration and the IDR
            # NAL; retain them together for late viewers.
            self._latest_legacy_keyframe = (bytes(nal), bytes(config))
            self._startup_signal.set()
        reset_needed = False
        with self._clients_lock:
            clients = list(self.clients.values())
        for client in clients:
            before = client.drops
            dropped = client.push_frame(nal, keyframe=keyframe, config=config)
            recovered = False
            if dropped:
                recovered = self._recover_client_from_cached_keyframe(client)
            if client.drops != before:
                log.warning(
                    "VIDEO_CLIENT_DROP device=%s client=%s user=%s drops=%s recovered=%s",
                    self.device_id,
                    client.id,
                    client.username,
                    client.drops,
                    recovered,
                )
            reset_needed = reset_needed or dropped
        if reset_needed and self.single_client_reset_allowed():
            self.schedule_video_reset("queue_overflow")

    def _recover_client_from_cached_keyframe(self, client: ClientSession) -> bool:
        """Recover one viewer without resetting a stream shared by other viewers."""
        with self._clients_lock:
            cached_raw = self._latest_raw_keyframe
            cached_legacy = self._latest_legacy_keyframe
            stream_mode = self.effective_stream_mode
        if stream_mode == "legacy" and cached_legacy:
            return client.recover_with_legacy_keyframe(cached_legacy[0], cached_legacy[1])
        if stream_mode != "legacy" and cached_raw:
            if client.raw_after_rtc:
                # Overflow after the handoff must not reintroduce a preview-
                # only keyframe. Keep the ordinary sequence guard as well.
                sequence = _raw_v2_sequence(cached_raw)
                if (
                    client.terminated or not client.needs_keyframe or sequence is None
                    or not _raw_sequence_is_newer(sequence, client.last_raw_sequence_delivered)
                ):
                    return False
                client.clear_queue()
                return self._replay_rtc_resume_gop(client, cached_raw)
            if self._raw_tail is not None and client.recover_with_raw_keyframe(cached_raw):
                self._replay_raw_tail(client)
                return not client.needs_keyframe
        return False

    def _replay_raw_tail(self, client: ClientSession) -> None:
        # Called on the publisher event loop immediately after queuing the IDR.
        # Leave headroom for live frames while the socket sends its hello.
        tail = self._raw_tail
        if (
            tail is None
            or client.queue.qsize() + len(tail) >= client.soft_limit()
            or client.queue_bytes + self._raw_tail_bytes > client.queue_max_bytes
        ):
            # Keep the preview, then resume only at the next independent frame.
            client.needs_keyframe = True
            return
        for packet in tail:
            client.push_access_unit(packet)

    def _replay_rtc_resume_gop(self, client: ClientSession, keyframe: bytes | None) -> bool:
        """Prime a new fallback decoder only with a complete, live-edge GOP."""
        tail = self._raw_tail
        at = self._latest_raw_keyframe_at
        newest = self._last_published_frame_at
        if (
            keyframe is None or tail is None or at is None or newest is None
            or newest - at > _RTC_RAW_BOOTSTRAP_MAX_SPAN_SECONDS
            or _raw_v2_sequence(tail[-1] if tail else keyframe) != self._raw_frame_sequence
            or client.queue.qsize() + 1 + len(tail) >= client.soft_limit()
            or client.queue_bytes + len(keyframe) + self._raw_tail_bytes > client.queue_max_bytes
        ):
            return False
        if client.push_access_unit(keyframe, keyframe=True):
            return False
        self._replay_raw_tail(client)
        return not client.needs_keyframe

    def frame_cadence(self, now: float, window_ms: int) -> dict:
        """Report the largest ingress gap with its own PTS delta, on the video loop."""
        start = now - min(3000, max(100, window_ms)) / 1000
        rows = [row for row in self._cadence if start <= row[0] <= now]
        result = {"gatewayFrames": len(rows)}
        if not rows:
            return result
        result["gatewayAgeMs"] = round((now - rows[-1][0]) * 1000, 1)
        result["gatewayWorkMs"] = round(1000 * max(row[1] - row[0] for row in rows), 1)
        if len(rows) >= 2:
            a, b = max(zip(rows, rows[1:]), key=lambda pair: pair[1][0] - pair[0][0])
            result["gatewayGapMs"] = round((b[0] - a[0]) * 1000, 1)
            result["gatewayGapAgeMs"] = round((now - b[0]) * 1000, 1)
            result["gatewaySeq"] = b[3]
            if a[2] is not None and b[2] is not None and 0 < b[2] - a[2] <= 3_000_000:
                result["sourcePtsGapMs"] = round((b[2] - a[2]) / 1000, 1)
        return result

    def publish_access_unit(
        self,
        payload: bytes,
        *,
        keyframe: bool,
        contains_config: bool = False,
        discontinuity: bool = False,
        generation: int | None = None,
        width: int = 0,
        height: int = 0,
        received_at: float | None = None,
        pts_us: int | None = None,
    ) -> None:
        if generation is not None and not self._generation_is_current(generation):
            return
        if not payload:
            return
        now = time.monotonic()
        if self._last_published_frame_at is not None:
            gap_ms = max(0.0, (now - self._last_published_frame_at) * 1000.0)
            self._last_published_frame_gap_ms = round(gap_ms, 1)
            self._max_published_frame_gap_ms = max(self._max_published_frame_gap_ms, gap_ms)
        self._last_published_frame_at = now
        self._published_frame_count += 1
        self._raw_frame_sequence = (self._raw_frame_sequence + 1) & 0xFFFFFFFF or 1
        if discontinuity:
            self._cadence.clear()
        if received_at is not None and received_at <= now:
            self._cadence.append((received_at, now, pts_us, self._raw_frame_sequence))
        packet_width = int(width or self._video_width)
        packet_height = int(height or self._video_height)
        packet_width = packet_width if 0 <= packet_width <= 0xFFFF else 0
        packet_height = packet_height if 0 <= packet_height <= 0xFFFF else 0
        try:
            packet = pack_raw_v2_packet(
                RawV2Packet(
                    frame_sequence=self._raw_frame_sequence,
                    config_generation=self._raw_config_generation,
                    arrival_timestamp_us=int(time.time() * 1_000_000),
                    width=packet_width,
                    height=packet_height,
                    payload=payload,
                    keyframe=keyframe,
                    contains_config=contains_config,
                    discontinuity=discontinuity,
                )
            )
        except ValueError as exc:
            self._raw_tail = None
            self._raw_tail_bytes = 0
            self.stream_health = "invalid_h264"
            self.last_error = str(exc)
            log.warning("VIDEO_RAW_V2_PACKET_DROP device=%s error=%s bytes=%s", self.device_id, exc, len(payload))
            return
        if keyframe and contains_config:
            # Store the complete packet, including its Raw v2 header, so the
            # sequence and config generation remain consistent for a viewer
            # joining after this frame was produced.
            self._latest_raw_keyframe = packet
            self._latest_raw_keyframe_at = now
            self._raw_tail = []
            self._raw_tail_bytes = 0
            self._startup_signal.set()
        elif discontinuity or contains_config or keyframe:
            self._clear_join_cache()
        elif self._raw_tail is not None:
            # Bound replay latency and per-device retention independently of the
            # number of viewers. Never replay a partial chain of reference frames.
            if len(self._raw_tail) >= 16 or self._raw_tail_bytes + len(packet) > 2 * 1024 * 1024:
                self._raw_tail = None
                self._raw_tail_bytes = 0
            else:
                self._raw_tail.append(packet)
                self._raw_tail_bytes += len(packet)
        reset_needed = False
        with self._clients_lock:
            clients = list(self.clients.values())
        for client in clients:
            if client.rtc_active or (client.raw_after_rtc and client.needs_keyframe and not (keyframe and contains_config)):
                continue
            before = client.drops
            was_waiting = client.needs_keyframe
            dropped = client.push_access_unit(packet, keyframe=keyframe)
            recovered = False
            if dropped:
                recovered = self._recover_client_from_cached_keyframe(client)
            if client.raw_after_rtc:
                if not client.needs_keyframe:
                    client.raw_fallback_wait = None
                elif dropped and not was_waiting:
                    self._remember_rtc_raw_wait(client)
            if client.drops != before:
                log.warning(
                    "VIDEO_CLIENT_DROP device=%s client=%s user=%s drops=%s queue_bytes=%s recovered=%s",
                    self.device_id,
                    client.id,
                    client.username,
                    client.drops,
                    client.queue_bytes,
                    recovered,
                )
            reset_needed = reset_needed or (dropped and not recovered)
        if reset_needed and self.request_sync_frame():
            return
        if reset_needed and self.single_client_reset_allowed():
            if len(clients) == 1 and clients[0].raw_after_rtc:
                self.schedule_video_reset("rtc_fallback", waiting_client=clients[0])
            elif len(clients) == 1 and (self.encoder or {}).get("short_gop"):
                # Late ADB packets can arrive in a burst with an IDR already
                # in flight. Keep forwarding frames and defer only the reset.
                self.loop.call_later(
                    0.20, self._check_keyframe_progress, clients[0].id, self._current_video_generation(), "queue_overflow"
                )
            else:
                self.schedule_video_reset("queue_overflow")

    def add_client(self, client: ClientSession) -> None:
        with self._clients_lock:
            self.disconnect_delay = None
            self.clients[client.id] = client
            self.last_client_left_at = None
            client_count = len(self.clients)
        log.info("VIDEO_CLIENT_ADD device=%s client=%s user=%s clients=%s", self.device_id, client.id, client.username, client_count)
        self.prime_client(client, reason="client_join")

    def attach_client(self, client: ClientSession, reservation_token: str = "") -> bool:
        normalized = str(reservation_token or "").strip()
        with self._clients_lock:
            if not self.running or self._restart_in_progress:
                return False
            if normalized and not self._consume_viewer_reservation_locked(normalized, client.username):
                return False
            client.viewer_token = normalized
            self.disconnect_delay = None
            self.clients[client.id] = client
            self.last_client_left_at = None
            client_count = len(self.clients)
        log.info("VIDEO_CLIENT_ADD device=%s client=%s user=%s clients=%s", self.device_id, client.id, client.username, client_count)
        self.prime_client(client, reason="client_join")
        return True

    def _reprime_clients_after_restart(self, was_restart: bool) -> None:
        """Quality change restarted the encoder: existing viewers hold a dead decoder state.

        ``_reset_video_state()`` clears the cached keyframes, so without this the viewer
        waits for the encoder's next *natural* IDR.  Measured on the RK3588 cloud phones
        that gap is ~5s (irregular: 0.2-0.5s pairs then ~5.1-5.3s), and with a static
        screen it can be much longer because scrcpy only encodes on screen change.
        Re-priming pushes the freshly cached keyframe immediately and asks for a reset,
        which the encoder answers with an IDR right away (measured 5ms).
        """
        if not was_restart:
            return
        with self._clients_lock:
            clients = list(self.clients.values())
        for client in clients:
            # keep_boundary: 不要把 _advance_video_generation 放进队列的 StreamReset 冲掉，
            # 客户端要靠它重建解码器（既有测试也盯着这个契约）。
            self.prime_client(client, reason="quality_restart", keep_boundary=True)
            if client.rtc_requested and getattr(self.scrcpy, "rtc", None):
                client.push_notice({"type": "rtc_ready", "rtc_epoch": self._current_video_generation()})
            elif (client.rtc_requested and getattr(self.scrcpy, "rtc_fallback_reason", None)
                  and not client.queue.full()):
                # stream_reset precedes startup. A late diagnostic must never evict the primed frames.
                client.push_notice({"type": "rtc_upstream_fallback", "rtc_epoch": self._current_video_generation()})

    def _gateway_sync(self, generation, bridge):
        # A hole upstream can stop all publishing. Only a current gateway may
        # bypass the browser refresh guard, still using the common limiter.
        if self._generation_is_current(generation) and getattr(self.scrcpy, "rtc", None) is bridge:
            self.request_sync_frame()

    def request_sync_frame(self, *, stalled: bool = False) -> bool:
        """One outstanding encoder hint per capture, independent of viewer count."""
        source = self.scrcpy
        if not self.running or getattr(source, "supports_sync_frame", False) is not True:
            return False
        now = time.monotonic()
        if stalled and (self._last_published_frame_at is None or now - self._last_published_frame_at > 0.3):
            return False
        if self._sync_task and not self._sync_task.done():
            return True
        generation = self._current_video_generation()
        # Consecutive IDRs can share one coarse monotonic clock tick.
        previous = _raw_v2_sequence(self._latest_raw_keyframe or b"")

        async def send():
            # Only the hint is rate-limited. Video continues without waiting.
            delay = self._next_sync - time.monotonic()
            if delay > 0:
                await asyncio.sleep(delay)
            if (not self.running or not self.clients or self.scrcpy is not source
                    or not self._generation_is_current(generation)
                    or previous != _raw_v2_sequence(self._latest_raw_keyframe or b"")):
                return
            self._next_sync = time.monotonic() + 0.5
            try:
                await asyncio.to_thread(self._send_control_to, source, b"\x7e")
            except OSError:
                log.warning("VIDEO_SYNC_UNAVAILABLE device=%s", self.device_id)

        self._sync_task = self.loop.create_task(send())
        return True

    def prime_client(
        self,
        client: ClientSession,
        reason: str = "player_reset",
        *,
        keep_boundary: bool = False,
    ) -> None:
        with self._clients_lock:
            was_waiting = client.needs_keyframe
            if not keep_boundary:
                client.clear_queue()
            client.needs_keyframe = True
            reset_allowed = self._single_client_reset_allowed_locked()
            cached_raw = self._latest_raw_keyframe
            cached_legacy = self._latest_legacy_keyframe
            stream_mode = self.effective_stream_mode
            if reason == "rtc_fallback":
                client.raw_after_rtc = True
        if client.raw_after_rtc and not client.rtc_active and stream_mode != "legacy":
            # A preview-only IDR would make the rebuilt MSE player look ready
            # while it discards every following delta until a fresh IDR.
            # Apply the same rule to retries on this Raw v2 connection.
            resumed = not client.terminated and self._replay_rtc_resume_gop(client, cached_raw)
            if resumed:
                client.raw_fallback_wait = None
            elif not client.terminated and (reason == "rtc_fallback" or not was_waiting):
                self._remember_rtc_raw_wait(client)
            if reason == "rtc_fallback":
                at = self._latest_raw_keyframe_at
                log.info(
                    "RTC_RAW_RESUME device=%s client=%s bootstrap=%s key_age_ms=%s sole_viewer=%s",
                    self.device_id, client.id, "cached_gop" if resumed else "waiting_idr",
                    int((time.monotonic() - at) * 1000) if at is not None else None, reset_allowed,
                )
            if not resumed and not client.terminated and not self.request_sync_frame() and reset_allowed:
                self.schedule_video_reset("rtc_fallback", waiting_client=client)
            return
        # Feed a decoder-ready frame immediately when one is available.  The
        # reset request below is still sent for a fresh IDR, but a slow or
        # unsupported reset no longer leaves the UI stuck at "waiting for
        # keyframe".
        if stream_mode == "legacy" and cached_legacy:
            client.push_frame(cached_legacy[0], keyframe=True, config=cached_legacy[1])
        elif stream_mode != "legacy" and cached_raw:
            if not client.push_access_unit(cached_raw, keyframe=True):
                self._replay_raw_tail(client)
        if (client.needs_keyframe and not client.terminated and stream_mode == "raw"
                and (reason == "player_reset" or (reason == "client_join" and not client.rtc_requested))
                and self._last_published_frame_at is not None and self.request_sync_frame()):
            return
        # Never restart the shared encoder just to negotiate a viewer or switch playback.
        if reason == "rtc_fallback" or (reason in ("client_join", "quality_restart") and getattr(self.scrcpy, "rtc", None)):
            return
        if reset_allowed and reason == "client_join" and (self.encoder or {}).get("short_gop"):
            # Restarting MediaCodec while its initial IDR is being produced
            # costs a second capture setup. Keep a bounded fallback for stalls.
            if not cached_raw and not self._startup_signal.is_set():
                self.loop.call_later(0.35, self._check_keyframe_progress, client.id, self._current_video_generation())
                return
            if (not client.needs_keyframe and self._last_published_frame_at is not None
                    and time.monotonic() - self._last_published_frame_at < 0.2):
                return
        log.info("VIDEO_CLIENT_WAIT_FRESH_KEYFRAME device=%s client=%s user=%s reason=%s", self.device_id, client.id, client.username, reason)
        if reset_allowed:
            self.schedule_video_reset(reason)

    def _check_keyframe_progress(self, client_id: str, generation: int, reason: str = "client_join") -> None:
        if not self.running or not self._generation_is_current(generation):
            return
        with self._clients_lock:
            client = self.clients.get(client_id)
            if (not client or client.terminated or not client.needs_keyframe
                    or not self._single_client_reset_allowed_locked()):
                return
        self.schedule_video_reset(reason)

    def _remember_rtc_raw_wait(self, client: ClientSession) -> None:
        if self.scrcpy is not None:
            client.raw_fallback_wait = RawFallbackWait(self._current_video_generation(), self.scrcpy)

    def _recheck_rtc_refresh_after_viewer_change_locked(self) -> None:
        if not self.running or len(self.clients) != 1 or self._viewer_reservations:
            return
        client = next(iter(self.clients.values()))
        ticket = client.raw_fallback_wait
        if ticket is not None and client.needs_keyframe and not client.terminated and not self.loop.is_closed():
            # Purging reservations can also happen in the final reset worker.
            # Schedule only a recheck on the owner loop; never create a task here.
            self.loop.call_soon_threadsafe(self._recheck_rtc_raw_wait, client, ticket)

    def _recheck_rtc_raw_wait(self, client: ClientSession, ticket: RawFallbackWait) -> None:
        with self._clients_lock:
            if (self.scrcpy is not ticket.source
                    or not self._video_reset_allowed_locked(ticket.generation, client, ticket)):
                return
            if not self.request_sync_frame():
                self.schedule_video_reset("rtc_fallback", waiting_client=client)

    def schedule_video_reset(self, reason: str, *, waiting_client: ClientSession | None = None) -> None:
        source = self.scrcpy
        if not self.running or not source:
            return
        ticket = waiting_client.raw_fallback_wait if waiting_client is not None else None
        if self._video_reset_task and not self._video_reset_task.done():
            if waiting_client is not None and ticket is not None:
                # A worker could already have rejected a late join, but not yet
                # returned. Revisit this exact ticket once that attempt settles.
                self._deferred_rtc_refresh = (waiting_client, ticket)
            return
        generation = self._current_video_generation()
        task = self.loop.create_task(
            self.request_video_reset(reason, generation, waiting_client=waiting_client,
                                     expected_source=source, expected_wait=ticket)
        )
        self._video_reset_task = task
        self._deferred_rtc_refresh = None

        def clear_task(completed: asyncio.Task) -> None:
            if self._video_reset_task is completed:
                self._video_reset_task = None
                deferred, self._deferred_rtc_refresh = self._deferred_rtc_refresh, None
                if deferred is not None:
                    self._recheck_rtc_raw_wait(*deferred)

        task.add_done_callback(clear_task)

    def _video_reset_allowed_locked(
        self, generation: int, waiting_client: ClientSession | None, expected_wait: RawFallbackWait | None = None,
    ) -> bool:
        if (
            not self._generation_is_current(generation)
            or not self.running
            or not self.scrcpy
            or not self._single_client_reset_allowed_locked()
        ):
            return False
        return waiting_client is None or (
            self.clients.get(waiting_client.id) is waiting_client
            and not waiting_client.terminated
            and not waiting_client.rtc_active
            and waiting_client.raw_after_rtc
            and waiting_client.needs_keyframe
            and (expected_wait is None or waiting_client.raw_fallback_wait is expected_wait)
        )

    async def request_video_reset(
        self,
        reason: str,
        generation: int | None = None,
        *,
        waiting_client: ClientSession | None = None,
        expected_source: Scrcpy | None = None,
        expected_wait: RawFallbackWait | None = None,
    ) -> bool:
        expected_generation = self._current_video_generation() if generation is None else generation
        async with self._video_reset_lock:
            with self._clients_lock:
                if ((expected_source is not None and self.scrcpy is not expected_source)
                        or not self._video_reset_allowed_locked(expected_generation, waiting_client, expected_wait)):
                    return False
                scrcpy = self.scrcpy
            wait_seconds = rt.get("VIDEO_RESET_COOLDOWN", VIDEO_RESET_COOLDOWN) - (time.monotonic() - self._last_video_reset_at)
            if waiting_client is not None:
                wait_seconds = max(wait_seconds, _RTC_RAW_IDR_GRACE_SECONDS)
            if wait_seconds > 0:
                await asyncio.sleep(wait_seconds)
            with self._clients_lock:
                if (self.scrcpy is not scrcpy
                        or not self._video_reset_allowed_locked(expected_generation, waiting_client, expected_wait)):
                    return False
                # A fresh IDR may also arrive during the reset cooldown. Never
                # cancel explicit non-fallback player resets on this basis.
                if reason == "queue_overflow" and self.effective_stream_mode != "legacy":
                    if not any(c.needs_keyframe and not c.terminated for c in self.clients.values()):
                        return False
            self._last_video_reset_at = time.monotonic()
            try:
                ok = await asyncio.to_thread(
                    self._send_video_reset_if_single_client,
                    scrcpy,
                    expected_generation,
                    waiting_client,
                    expected_wait,
                )
            except Exception as exc:
                self.last_error = str(exc)
                log.warning("VIDEO_RESET_FAILED device=%s reason=%s generation=%s error=%s", self.device_id, reason, expected_generation, exc)
                return False
            if ok:
                log.info("VIDEO_RESET_REQUESTED device=%s reason=%s generation=%s", self.device_id, reason, expected_generation)
            else:
                log.warning("VIDEO_RESET_FAILED device=%s reason=%s generation=%s error=%s", self.device_id, reason, expected_generation, self.last_error)
            return ok

    def _send_video_reset_if_single_client(
        self,
        scrcpy: Scrcpy,
        expected_generation: int,
        waiting_client: ClientSession | None = None,
        expected_wait: RawFallbackWait | None = None,
    ) -> bool:
        with self._clients_lock:
            if (self.scrcpy is not scrcpy
                    or not self._video_reset_allowed_locked(expected_generation, waiting_client, expected_wait)):
                return False
            viewer = next(iter(self.clients.values()))
            ticket = viewer.raw_fallback_wait
            ok = self._send_control_to(scrcpy, SCRCPY_RESET_VIDEO_MESSAGE)
            if ok and viewer.raw_fallback_wait is ticket:
                viewer.raw_fallback_wait = None
            return ok

    def remove_client(self, client_id: str) -> None:
        with self._clients_lock:
            removed = self.clients.pop(client_id, None)
            self.disconnect_delay = None
            self._purge_viewer_reservations_locked()
            if self.running and not self.clients and not self._viewer_reservations:
                self.last_client_left_at = time.monotonic()
            if removed is not None:
                removed.raw_fallback_wait = None
                self._recheck_rtc_refresh_after_viewer_change_locked()
            client_count = len(self.clients)
        log.info("VIDEO_CLIENT_REMOVE device=%s client=%s clients=%s", self.device_id, client_id, client_count)

    def resolve_departing_client(self, client_id: str, username: str, viewer_token: str = "") -> tuple[str, bool]:
        normalized_id = str(client_id or "").strip()
        normalized_user = str(username or "")
        normalized_token = str(viewer_token or "").strip()
        with self._clients_lock:
            if normalized_id:
                departing = self.clients.get(normalized_id)
                if departing is not None and departing.username == normalized_user:
                    return normalized_id, False
                return "", bool(departing is not None or self.clients)
            if normalized_token:
                for candidate in self.clients.values():
                    if candidate.username == normalized_user and candidate.viewer_token == normalized_token:
                        return candidate.id, False
                return "", bool(self.clients)
            # An unidentified departure must not interrupt an attached viewer.
            return "", False

    def has_other_viewers(self, departing: str) -> bool:
        with self._clients_lock:
            self._purge_viewer_reservations_locked()
            return bool(self._viewer_reservations) or any(key != departing for key in self.clients)

    def send_control(self, payload: bytes) -> bool:
        return self._send_control_to(self.scrcpy, payload)

    def _send_control_to(self, scrcpy: Scrcpy | None, payload: bytes) -> bool:
        with self._control_send_lock:
            if self.scrcpy is not scrcpy:
                # A late write for a retired transport must not mark the
                # replacement encoder as failed.
                return False
            if not self.running or not scrcpy:
                self.last_error = "mirror is not running"
                return False
            return bool(scrcpy.scrcpy_send_control(payload))

    def send_control_for_epoch(self, payload: bytes, expected_epoch: int) -> bool:
        with _control_device_lock(self.device_id):
            with _control_epoch_lock:
                if _control_lock_epochs.get(self.device_id, 0) != expected_epoch:
                    self.last_error = "control lock changed"
                    return False
            return self.send_control(payload)
