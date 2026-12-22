from concurrent.futures import ThreadPoolExecutor
from threading import Lock, Thread
import logging
import subprocess
import socket
import struct
import time
import zipfile
from adb_manager import ADBManager
from app.rtc_bridge import RTCBridge
from app.config import env_bool as _read_env_bool
from app.config import env_float as _read_env_float
from app.config import env_int as _read_env_int
from app.config import env_str as _read_env_str
from app.config_defaults import DEFAULTS
from app import runtime_settings as rt

log = logging.getLogger("webscrcpy.scrcpy")

SCRCPY_SERVER_VERSION = rt.environment_value("SCRCPY_SERVER_VERSION") or DEFAULTS["SCRCPY_SERVER_VERSION"]
if SCRCPY_SERVER_VERSION not in ("3.1", "5.1"):
    raise ValueError("Unsupported SCRCPY_SERVER_VERSION")
SERVER_FILES = {"3.1": "scrcpy-server", "5.1": "scrcpy-server-v5.1"}
SCRCPY_SERVER_PATH = SERVER_FILES[SCRCPY_SERVER_VERSION]
# Opt in one exact ADB target only. Never interpolate this value into a shell command.
SCRCPY_RK_SHORT_GOP_TARGET = _read_env_str("SCRCPY_RK_SHORT_GOP_TARGET", "")
SCRCPY_RK_FIXED_GOP_TARGET = _read_env_str("SCRCPY_RK_FIXED_GOP_TARGET", "")
DEVICE_SERVER_PATH = "/data/local/tmp/scrcpy-server.jar"
BASE_PORT = 6666  # Base local forward port; avoid conflict with 5555.
SCRCPY_I_FRAME_INTERVAL = max(
    1,
    _read_env_int("SCRCPY_I_FRAME_INTERVAL", DEFAULTS["SCRCPY_I_FRAME_INTERVAL"]),
)
# 上游 scrcpy（PR #6670）把这两个 MediaFormat 提示当作默认值下发：
#   priority=0 —— 声明实时优先级（Android 文档：0 为 realtime，适用于采集/实时通信场景）
#   latency=1  —— 编码器排队 1 帧就应输出（文档明确：编码器不支持时该键被忽略）
# 未实现这两个键的编码器会直接忽略，因此默认开启与上游一致；保留开关是为了让
# 真机 A/B 或异常设备（例如 legacy OMX 编码器）能整体退回，而不必改代码。
SCRCPY_LOW_LATENCY_ENCODER_HINTS = _read_env_bool(
    "SCRCPY_LOW_LATENCY_ENCODER_HINTS",
    DEFAULTS["SCRCPY_LOW_LATENCY_ENCODER_HINTS"],
)
# Android MediaCodecInfo.EncoderCapabilities。默认不覆盖设备的码率策略。
_BITRATE_MODES = {"vbr": 1, "cbr": 2}
SCRCPY_BITRATE_MODE = _read_env_str(
    "SCRCPY_BITRATE_MODE", DEFAULTS["SCRCPY_BITRATE_MODE"], empty_is_default=True
).strip().lower()
if SCRCPY_BITRATE_MODE != "auto" and SCRCPY_BITRATE_MODE not in _BITRATE_MODES:
    log.warning("Invalid SCRCPY_BITRATE_MODE=%r, using auto", SCRCPY_BITRATE_MODE)
    SCRCPY_BITRATE_MODE = "auto"

# scrcpy server 的日志级别。此前硬编码 VERBOSE，而当时的读取路径只读 stderr ——
# 实测 Ln 把 VERBOSE/DEBUG/INFO 写到 stdout、WARN/ERROR 写到 stderr，于是这些行
# 既没进日志、也没被排空（见 start_server 的说明，那个管道会被写满并阻塞子进程）。
# 现在 stdout/stderr 已合并读干，级别只是一个音量旋钮：
#   实测每个会话 VERBOSE=8 行、INFO=2 行（都是启动期一次性输出，不含逐帧日志），
#   而 VERBOSE 多出来的正是排障最有用的几行：选中的编码器型号与实际生效的
#   video_codec_options。成本可忽略，故默认保持 VERBOSE，需要安静时再调低。
# 注意：服务端用 Ln.Level.valueOf() 解析，非法值会直接让 server 启动失败，
# 所以这里必须白名单校验，绝不能把用户的任意字符串透传下去。
SCRCPY_SERVER_LOG_LEVELS = ("VERBOSE", "DEBUG", "INFO", "WARN", "ERROR")
SCRCPY_SERVER_LOG_LEVEL = _read_env_str(
    "SCRCPY_SERVER_LOG_LEVEL",
    DEFAULTS["SCRCPY_SERVER_LOG_LEVEL"],
    empty_is_default=True,
).upper()
if SCRCPY_SERVER_LOG_LEVEL not in SCRCPY_SERVER_LOG_LEVELS:
    log.warning(
        "SCRCPY_SERVER_LOG_LEVEL=%r 不是合法级别，回退到 VERBOSE（可选：%s）",
        _read_env_str("SCRCPY_SERVER_LOG_LEVEL", DEFAULTS["SCRCPY_SERVER_LOG_LEVEL"]),
        "/".join(SCRCPY_SERVER_LOG_LEVELS),
    )
    SCRCPY_SERVER_LOG_LEVEL = "VERBOSE"
# 判断某一行是否值得当作 last_error（scrcpy server 的 Ln 输出形如 "ERROR: ..."）。
_SERVER_ERROR_MARKERS = ("ERROR", "WARN", "Exception", "error", "failed", "Failed")
SOCKET_READY_TIMEOUT = max(
    1.0,
    _read_env_float("SCRCPY_SOCKET_READY_TIMEOUT", DEFAULTS["SCRCPY_SOCKET_READY_TIMEOUT"]),
)
ADB_COMMAND_TIMEOUT = max(
    1.0,
    _read_env_float("SCRCPY_ADB_COMMAND_TIMEOUT", DEFAULTS["SCRCPY_ADB_COMMAND_TIMEOUT"]),
)
SCRCPY_CONTROL_SEND_TIMEOUT_SECONDS = max(
    0.1,
    min(
        30.0,
        _read_env_float(
            "SCRCPY_CONTROL_SEND_TIMEOUT_SECONDS",
            DEFAULTS["SCRCPY_CONTROL_SEND_TIMEOUT_SECONDS"],
        ),
    ),
)
SOCKET_KEEPALIVE_ENABLED = _read_env_bool(
    "SCRCPY_SOCKET_KEEPALIVE",
    DEFAULTS["SCRCPY_SOCKET_KEEPALIVE"],
)
SOCKET_KEEPALIVE_IDLE = max(
    5,
    _read_env_int("SCRCPY_SOCKET_KEEPALIVE_IDLE", DEFAULTS["SCRCPY_SOCKET_KEEPALIVE_IDLE"]),
)
SOCKET_KEEPALIVE_INTERVAL = max(
    1,
    _read_env_int("SCRCPY_SOCKET_KEEPALIVE_INTERVAL", DEFAULTS["SCRCPY_SOCKET_KEEPALIVE_INTERVAL"]),
)
SOCKET_KEEPALIVE_COUNT = max(
    1,
    _read_env_int("SCRCPY_SOCKET_KEEPALIVE_COUNT", DEFAULTS["SCRCPY_SOCKET_KEEPALIVE_COUNT"]),
)
_FORWARD_SETUP_LOCK = Lock()
_RESERVED_FORWARD_PORTS: set[int] = set()
_ORPHAN_FORWARD_PORTS: dict[int, tuple[str, str]] = {}
_ORPHAN_FORWARD_REAPER = Lock()


def _supports_sync_frame(path):
    # Pre-extension builds understand bitrate only. Never send a new opcode
    # to those servers or to an unmodified upstream jar.
    try:
        with zipfile.ZipFile(path) as server:
            return server.comment == b"ScrcpyGate:sync-frame-v1"
    except (OSError, zipfile.BadZipFile):
        return False


def _control_wire(data, version):
    # Browser scroll units are normalized for 3.1. 5.1 multiplies both axes by 16.
    if version != "5.1" or len(data) != 21 or data[0] != 3:
        return data
    x, y = struct.unpack_from(">hh", data, 13)
    return bytes(data[:13]) + struct.pack(">hh", round(x / 16), round(y / 16)) + bytes(data[17:])


def _forward_command(adb_path, target, *args):
    cmd = [adb_path]
    if target:
        cmd.extend(["-s", target])
    cmd.extend(["forward", *args])
    return cmd


def _forward_is_listed(adb_path, target, port):
    """Return whether this target still owns the local forward, or None if unknown."""
    try:
        result = subprocess.run(
            [adb_path, "forward", "--list"],
            capture_output=True,
            text=True,
            check=False,
            timeout=ADB_COMMAND_TIMEOUT,
        )
    except Exception as exc:
        log.warning("ADB_FORWARD_LIST_FAILED port=%s target=%s error=%s", port, target, exc)
        return None
    if result.returncode != 0:
        log.warning(
            "ADB_FORWARD_LIST_FAILED port=%s target=%s returncode=%s",
            port,
            target,
            result.returncode,
        )
        return None
    local = f"tcp:{port}"
    for line in (result.stdout or "").splitlines():
        fields = line.split()
        if len(fields) >= 3 and fields[0] == target and fields[1] == local:
            return True
    return False


def _remove_adb_forward(adb_path, target, port):
    """Remove a forward and verify ambiguous failures against adb's forward table."""
    try:
        result = subprocess.run(
            _forward_command(adb_path, target, "--remove", f"tcp:{port}"),
            check=False,
            timeout=ADB_COMMAND_TIMEOUT,
        )
        if result.returncode == 0:
            return True
        log.warning(
            "ADB_FORWARD_CLEAN_FAILED port=%s target=%s returncode=%s",
            port,
            target,
            result.returncode,
        )
    except Exception as exc:
        log.warning("ADB_FORWARD_CLEAN_FAILED port=%s target=%s error=%s", port, target, exc)
    listed = _forward_is_listed(adb_path, target, port)
    if listed is False:
        log.info("ADB_FORWARD_ALREADY_ABSENT port=%s target=%s", port, target)
        return True
    return False


def _remember_orphan_forward(adb_path, target, port):
    with _FORWARD_SETUP_LOCK:
        _ORPHAN_FORWARD_PORTS[port] = (adb_path, target)
    log.warning("ADB_FORWARD_CLEAN_PENDING port=%s target=%s", port, target)


def _forget_orphan_forward(adb_path, target, port):
    with _FORWARD_SETUP_LOCK:
        if _ORPHAN_FORWARD_PORTS.get(port) == (adb_path, target):
            _ORPHAN_FORWARD_PORTS.pop(port, None)


def _retry_orphan_forward_cleanup():
    try:
        with _FORWARD_SETUP_LOCK:
            pending = list(_ORPHAN_FORWARD_PORTS.items())
        for port, (adb_path, target) in pending:
            with _FORWARD_SETUP_LOCK:
                if _ORPHAN_FORWARD_PORTS.get(port) != (adb_path, target) or port in _RESERVED_FORWARD_PORTS:
                    continue
                _RESERVED_FORWARD_PORTS.add(port)
            try:
                if _remove_adb_forward(adb_path, target, port):
                    _forget_orphan_forward(adb_path, target, port)
                    log.info("ADB_FORWARD_ORPHAN_CLEANED port=%s target=%s", port, target)
            finally:
                with _FORWARD_SETUP_LOCK:
                    _RESERVED_FORWARD_PORTS.discard(port)
    finally:
        _ORPHAN_FORWARD_REAPER.release()


def _schedule_orphan_forward_cleanup():
    # One old target's cleanup can take two ADB timeouts. Never put that
    # work in the startup path of a different capture.
    with _FORWARD_SETUP_LOCK:
        if not _ORPHAN_FORWARD_PORTS or not _ORPHAN_FORWARD_REAPER.acquire(blocking=False):
            return
    try:
        Thread(target=_retry_orphan_forward_cleanup, name="adb-forward-reaper", daemon=True).start()
    except RuntimeError:
        _ORPHAN_FORWARD_REAPER.release()
        log.exception("ADB_FORWARD_REAPER_START_FAILED")


def _configure_connected_socket(sock: socket.socket, *, receive_buffer: int = 0, tcp_nodelay: bool = False) -> None:
    """Apply low-latency and dead-peer detection options without platform assumptions."""
    if receive_buffer:
        sock.setsockopt(socket.SOL_SOCKET, socket.SO_RCVBUF, receive_buffer)
    if tcp_nodelay and hasattr(socket, "TCP_NODELAY"):
        sock.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
    if not SOCKET_KEEPALIVE_ENABLED or not hasattr(socket, "SO_KEEPALIVE"):
        return
    try:
        sock.setsockopt(socket.SOL_SOCKET, socket.SO_KEEPALIVE, 1)
        # Linux, Windows and recent BSD/Python builds expose these names. A
        # platform that does not support one of them simply keeps the base
        # SO_KEEPALIVE setting.
        for option_name, value in (
            ("TCP_KEEPIDLE", SOCKET_KEEPALIVE_IDLE),
            ("TCP_KEEPINTVL", SOCKET_KEEPALIVE_INTERVAL),
            ("TCP_KEEPCNT", SOCKET_KEEPALIVE_COUNT),
        ):
            option = getattr(socket, option_name, None)
            if option is not None:
                try:
                    sock.setsockopt(socket.IPPROTO_TCP, option, value)
                except OSError:
                    log.debug("SCRCPY_SOCKET_OPTION_UNSUPPORTED option=%s", option_name)
        # QUICKACK is a Linux optimisation for the receiving side. It is
        # intentionally best-effort because it is absent on Windows/macOS.
        quickack = getattr(socket, "TCP_QUICKACK", None)
        if quickack is not None:
            try:
                sock.setsockopt(socket.IPPROTO_TCP, quickack, 1)
            except OSError:
                log.debug("SCRCPY_SOCKET_OPTION_UNSUPPORTED option=TCP_QUICKACK")
    except OSError:
        log.debug("SCRCPY_SOCKET_KEEPALIVE_UNAVAILABLE")


class _RTCVideoUnavailable(ConnectionError):
    """The optional device agent did not take scrcpy’s video socket."""


class Scrcpy:
    def __init__(self):
        self.video_socket = None
        self.control_socket = None

        self.android_thread = None
        self.video_thread = None
        self.control_thread = None
        self.android_process = None
        self.auto_rate = None
        self.supports_sync_frame = False
        self.rtc = None
        self.rtc_fallback_reason = None
        self.server_version = SCRCPY_SERVER_VERSION
        self.webrtc_override = None
        
        self.adb_manager = ADBManager()
        self.adb_path = self.adb_manager.adb_path
        self.device_id = None
        self.device_address = None
        self.frame_interval = SCRCPY_I_FRAME_INTERVAL
        self.short_gop_active = False
        self.low_latency = SCRCPY_LOW_LATENCY_ENCODER_HINTS
        self.server_log_level = rt.get("SCRCPY_SERVER_LOG_LEVEL", SCRCPY_SERVER_LOG_LEVEL)
        self.encoder_name = ""
        self.bitrate_mode = SCRCPY_BITRATE_MODE
        self.stream_mode = "raw"
        self.last_error = ""
        self.local_port = None  # Dynamically allocated local port.
        self.stream_exit_callback = None
        self.timing_callback = None
        self._android_server_started_at = None
        self.unexpected_exit_reason = ""
        self._exit_notify_lock = Lock()
        self._exit_notified = False
        self._transport_ready = False
        
    @property
    def _adb_target(self):
        return self.device_address or self.device_id

    def _emit_timing(self, stage: str, started_at: float) -> None:
        """Report bounded startup timings without making instrumentation required."""
        elapsed_ms = round(max(0.0, (time.monotonic() - started_at) * 1000), 1)
        callback = getattr(self, "timing_callback", None)
        if callback is None:
            return
        try:
            callback(str(stage), elapsed_ms)
        except Exception:
            log.debug("SCRCPY_TIMING_CALLBACK_FAILED stage=%s", stage, exc_info=True)

    def find_available_port(self, start_port=BASE_PORT, max_attempts=100, excluded_ports=None):
        """Find an available local TCP port."""
        excluded = set(excluded_ports or ())
        for i in range(max_attempts):
            port = start_port + i
            if port in excluded:
                continue
            try:
                # Check whether the port can be bound locally.
                with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
                    s.bind(('127.0.0.1', port))
                    return port
            except OSError:
                continue
        raise Exception(f"Unable to find an available port after {max_attempts} attempts")
        
    def cleanup_adb_forward(self):
        """Remove the active ADB port forward."""
        port = self.local_port
        if not port:
            return True
        target = self._adb_target
        if not _remove_adb_forward(self.adb_path, target, port):
            # The reaper owns this mapping now. A later stop on this old
            # instance must not remove a new capture's reused port.
            _remember_orphan_forward(self.adb_path, target, port)
            self.local_port = None
            return False
        self.local_port = None
        _forget_orphan_forward(self.adb_path, target, port)
        log.info("ADB_FORWARD_CLEANED port=%s target=%s", port, self._adb_target)
        return True

    def push_server_to_device(self):
        log.info("SCRCPY_PUSH_SERVER target=%s", self._adb_target)
        cmd = [self.adb_path]
        if self._adb_target:
            cmd.extend(['-s', self._adb_target])
        extension = "scrcpy-server-auto-" + self.server_version
        self.supports_sync_frame = bool(self.rtc and self.server_version == "5.1" and _supports_sync_frame(extension))
        server = extension if self.auto_rate or self.supports_sync_frame else SERVER_FILES[self.server_version]
        cmd.extend(["push", server, self.rtc.jar if self.rtc else DEVICE_SERVER_PATH])
        
        try:
            result = subprocess.run(cmd, capture_output=True, text=True, timeout=ADB_COMMAND_TIMEOUT)
        except subprocess.TimeoutExpired:
            self.last_error = f"adb push timed out after {ADB_COMMAND_TIMEOUT:g}s"
            log.error("SCRCPY_PUSH_SERVER_TIMEOUT target=%s timeout=%s", self._adb_target, ADB_COMMAND_TIMEOUT)
            return False
        if result.returncode != 0:
            log.error("SCRCPY_PUSH_SERVER_FAILED target=%s stderr=%s", self._adb_target, result.stderr.strip())
            return False
        return True

    def setup_adb_forward(self):
        stale_port = self.local_port
        if not self.cleanup_adb_forward():
            raise RuntimeError(f"Unable to remove stale ADB forward tcp:{stale_port}")
        _schedule_orphan_forward_cleanup()
        with _FORWARD_SETUP_LOCK:
            excluded_ports = _RESERVED_FORWARD_PORTS | set(_ORPHAN_FORWARD_PORTS)
            reserved_port = self.find_available_port(excluded_ports=excluded_ports)
            _RESERVED_FORWARD_PORTS.add(reserved_port)
        log.info("ADB_FORWARD_SETUP port=%s target=%s", reserved_port, self._adb_target)

        cmd = _forward_command(
            self.adb_path,
            self._adb_target,
            f"tcp:{reserved_port}",
            "localabstract:scrcpy_" + self.rtc.scid if self.rtc else "localabstract:scrcpy",
        )

        try:
            subprocess.run(cmd, check=True, timeout=ADB_COMMAND_TIMEOUT)
        except subprocess.TimeoutExpired:
            _remember_orphan_forward(self.adb_path, self._adb_target, reserved_port)
            self.local_port = None
            raise
        except Exception:
            self.local_port = None
            raise
        else:
            self.local_port = reserved_port
        finally:
            with _FORWARD_SETUP_LOCK:
                _RESERVED_FORWARD_PORTS.discard(reserved_port)

    def start_server(self):
        log.info("SCRCPY_SERVER_START target=%s mode=%s bitrate=%s max_size=%s max_fps=%s bitrate_mode=%s",
                 self._adb_target, self.stream_mode, self.video_bit_rate, self.max_size, self.max_fps, self.bitrate_mode)
        cmd = [self.adb_path]
        if self._adb_target:
            cmd.extend(['-s', self._adb_target])
        server_cmd = self._build_server_command()
        cmd.extend(["shell", server_cmd])
        # scrcpy server 的 Ln 把 VERBOSE/DEBUG/INFO 写到 stdout、WARN/ERROR(含堆栈) 写到 stderr，
        # 用的是两个分别指向 FileDescriptor.out/err 的 PrintStream。此前我们只读 stderr 且
        # stdout=PIPE 从不排空，于是有两个后果：
        #   ① [server] INFO: Device/Encoder 这些有用的启动诊断一行都拿不到；
        #   ② 未被读取的 stdout 管道会被写满（Linux 默认 64KB），子进程随后阻塞在
        #      System.out 上 —— 若该次 Ln 调用发生在采集/编码路径，就会直接影响推流。
        # 合并成一个管道按顺序读干：既保留全部诊断，也彻底消除阻塞风险，
        # 并且让 SCRCPY_SERVER_LOG_LEVEL 可以安全地调高用于排障。
        self.android_process = subprocess.Popen(
            cmd,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
        )
        server_started_at = getattr(self, "_android_server_started_at", None)
        if server_started_at is not None:
            self._emit_timing("android_server", server_started_at)
        with self.android_process.stdout:
            last_any_line = self._drain_server_output()
        self.android_process.wait()
        if not self.last_error and last_any_line:
            # 全程没有错误行时，至少留下最后一行，便于判断 server 是怎么退出的。
            self.last_error = last_any_line
        log.info("SCRCPY_SERVER_STOPPED target=%s returncode=%s", self._adb_target, self.android_process.returncode)
        if not self.stop:
            self._notify_stream_exit(f"scrcpy server exited with code {self.android_process.returncode}")

    def _drain_server_output(self) -> str:
        """读干 server 的合并输出，返回最后一行原文（调用方决定要不要当 last_error）。

        stdout 与 stderr 已合并到同一个管道（见 start_server），所以这里既能拿到
        INFO 级诊断，也能拿到 WARN/ERROR。
        """
        last_any_line = ""
        while not self.stop:
            raw_line = self.android_process.stdout.readline()
            if not raw_line:
                break
            server_line = raw_line.decode(errors="replace").strip()
            if not server_line:
                # Blank diagnostics are not EOF. Keep draining so the child
                # cannot block on a full pipe while start_server waits for it.
                continue
            last_any_line = server_line
            # 只有像样的错误/告警行才覆盖 last_error：否则 INFO 诊断与 Java 堆栈的
            # 后续行（"\tat com.genymobile...") 会把真正的原因挤掉。
            if any(marker in server_line for marker in _SERVER_ERROR_MARKERS):
                self.last_error = server_line
            log.info("SCRCPY_SERVER target=%s line=%s", self._adb_target, server_line)
        return last_any_line

    def _build_server_command(self):
        version = getattr(self, "server_version", SCRCPY_SERVER_VERSION)
        codec_options = f"i-frame-interval={self.frame_interval}"
        # Rockchip counts the GOP against scrcpy's nominal 60 fps even at a
        # 30 fps cap. Keep the tested override away from grid and fallback encoders.
        self.short_gop_active = bool(
            SCRCPY_RK_SHORT_GOP_TARGET
            and version == "5.1"
            and self.encoder_name == "OMX.rk.video_encoder.avc"
            and self.stream_mode == "raw"
            and self.max_fps == 30
            and self.frame_interval == 1
            and self._adb_target == SCRCPY_RK_SHORT_GOP_TARGET
        )
        if self.short_gop_active:
            codec_options = "i-frame-interval:float=0.5,frame-rate=30"
        elif (self.low_latency and version == "5.1" and getattr(self, "rtc", None)
              and self.stream_mode == "raw" and 1 <= self.max_fps < 60):
            # With a one-second GOP we observed intervals of 29, 29 and 2
            # pictures on Rockchip AVC. The fractional hint usually gives 30.
            # Never lift the capture ceiling or affect adaptive sessions.
            if (SCRCPY_RK_FIXED_GOP_TARGET and getattr(self, "_adb_target", None) == SCRCPY_RK_FIXED_GOP_TARGET
                    and self.encoder_name == "OMX.rk.video_encoder.avc" and self.max_fps == 30
                    and self.frame_interval == 1 and getattr(self, "auto_rate", None) is None):
                codec_options = "i-frame-interval:float=1.04"
            codec_options += f",frame-rate={int(self.max_fps)}"
        if self.bitrate_mode in _BITRATE_MODES:
            codec_options += f",bitrate-mode={_BITRATE_MODES[self.bitrate_mode]}"
        if self.low_latency:
            codec_options += ",priority=0,latency=1"
        server_cmd = (
            f"CLASSPATH={DEVICE_SERVER_PATH} app_process / "
            f"com.genymobile.scrcpy.Server {version} "
            f"tunnel_forward=true log_level={self.server_log_level} "
            f"video_bit_rate={self.video_bit_rate} "
            f"video_codec=h264 "
            f"video_codec_options={codec_options} "
            f"audio=false"
        )
        if getattr(self, "rtc", None):
            if self.low_latency and getattr(self, "supports_sync_frame", False):
                server_cmd = "SG_DISPLAY_THREAD=1 " + server_cmd
            server_cmd = server_cmd.replace(DEVICE_SERVER_PATH, self.rtc.jar, 1)
            server_cmd += f" scid={self.rtc.scid} power_on=false clipboard_autosync=false cleanup=false"
        if self.encoder_name:
            server_cmd += f" video_encoder={self.encoder_name}"
        if self.stream_mode in ("raw", "legacy"):
            # Raw uses frame headers for access-unit boundaries; the legacy
            # parser expects Annex-B bytes only after the dummy-byte handshake.
            server_cmd += " send_device_meta=false"
            server_cmd += " send_frame_meta=true" if self.stream_mode == "raw" else " send_frame_meta=false"
            server_cmd += " send_stream_meta=false" if version == "5.1" else " send_codec_meta=false"
        if self.max_size > 0:
            server_cmd += f" max_size={self.max_size}"
        if self.max_fps > 0:
            # Rockchip capture timestamps fluctuate around the 30 fps cutoff.
            # Opt in only on the selected short-GOP device, never on grid.
            capture_fps = 31 if self.short_gop_active and getattr(self, "rtc", None) else self.max_fps
            server_cmd += f" max_fps={capture_fps}"
        return server_cmd

    def _connect_forward_socket(self, *, receive_buffer=0, tcp_nodelay=False, expect_dummy=False):
        retry_delay = 0.025
        deadline = time.monotonic() + SOCKET_READY_TIMEOUT
        last_error = None
        while time.monotonic() < deadline and not self.stop:
            process = self.android_process
            if process is not None and process.poll() is not None:
                raise ConnectionError(self.last_error or f"scrcpy server exited with code {process.returncode}")
            sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
            try:
                _configure_connected_socket(sock, receive_buffer=receive_buffer, tcp_nodelay=tcp_nodelay)
                sock.settimeout(min(1.0, max(0.1, deadline - time.monotonic())))
                sock.connect(('localhost', self.local_port))
                if expect_dummy:
                    dummy = sock.recv(1)
                    if dummy != b"\x00":
                        raise ConnectionError("scrcpy server did not confirm the forwarded connection")
                sock.settimeout(None)
                return sock
            except (OSError, ConnectionError, socket.error) as exc:
                last_error = exc
                sock.close()
                time.sleep(min(retry_delay, max(0, deadline - time.monotonic())))
                retry_delay = min(0.1, retry_delay * 1.5)
        raise ConnectionError(f"scrcpy socket was not ready: {last_error or 'timeout'}")

    def _notify_stream_exit(self, reason):
        if self.stop:
            return
        with self._exit_notify_lock:
            if self._exit_notified or self.stop:
                return
            self._exit_notified = True
            self.unexpected_exit_reason = reason
            # A failed attempt can be replaced before publication. Do not
            # queue an exit callback that could outlive that attempt.
            callback = self.stream_exit_callback if self._transport_ready else None
        if callback is None:
            return
        try:
            callback(reason)
        except Exception as exc:
            log.warning("SCRCPY_EXIT_CALLBACK_FAILED target=%s error=%s", self._adb_target, exc)

    def receive_video_data(self):
        log.info("SCRCPY_VIDEO_RECV_START target=%s mode=%s", self._adb_target, self.stream_mode)
        exit_reason = "video socket closed"
        try:
            while not self.stop:
                try:
                    data = self.video_socket.recv(65536)
                    if not data:
                        break
                    if self.auto_rate is not None:
                        self.auto_rate.total_bytes += len(data)
                    self.video_callback(data)
                except (OSError, ConnectionError, socket.error) as e:
                    if not self.stop:
                        self.last_error = str(e)
                        exit_reason = f"video socket error: {e}"
                        log.warning("SCRCPY_VIDEO_SOCKET_ERROR target=%s error=%s", self._adb_target, e)
                    break
        except (OSError, ConnectionError, socket.error) as e:
            if not self.stop:
                self.last_error = str(e)
                exit_reason = f"video socket error: {e}"
                log.warning("SCRCPY_VIDEO_SOCKET_INIT_ERROR target=%s error=%s", self._adb_target, e)
        log.info("SCRCPY_VIDEO_RECV_STOP target=%s", self._adb_target)
        if not self.stop:
            self._notify_stream_exit(exit_reason)

    def handle_control_conn(self):
        log.info("SCRCPY_CONTROL_RECV_START target=%s", self._adb_target)
        try:
            while not self.stop:
                try:
                    data = self.control_socket.recv(1024)
                    if not data:
                        break
                    log.debug("SCRCPY_CONTROL_RECV target=%s bytes=%s", self._adb_target, len(data))
                except socket.timeout:
                    # ``scrcpy_send_control`` temporarily bounds a write on
                    # the same full-duplex socket.  A concurrent recv can see
                    # that timeout; keep the reader alive and return to its
                    # normal blocking mode once the writer restores it.
                    if not self.stop:
                        continue
                    break
                except (OSError, ConnectionError, socket.error) as e:
                    if not self.stop:
                        log.warning("SCRCPY_CONTROL_SOCKET_ERROR target=%s error=%s", self._adb_target, e)
                    break
        except (OSError, ConnectionError, socket.error) as e:
            if not self.stop:
                log.warning("SCRCPY_CONTROL_SOCKET_INIT_ERROR target=%s error=%s", self._adb_target, e)
        log.info("SCRCPY_CONTROL_RECV_STOP target=%s", self._adb_target)

    def scrcpy_start(
        self,
        video_callback,
        video_bit_rate,
        max_size=0,
        max_fps=0,
        stream_mode="raw",
        stream_exit_callback=None,
        timing_callback=None,
    ):
        self.video_bit_rate = video_bit_rate
        self.max_size = max_size
        self.max_fps = max_fps
        self.stream_mode = stream_mode if stream_mode in ("raw", "protocol", "legacy") else "raw"
        self.video_callback = video_callback
        self.stream_exit_callback = stream_exit_callback
        self.timing_callback = timing_callback
        self.stop = False
        self.last_error = ""
        self.unexpected_exit_reason = ""
        self._exit_notified = False
        self._transport_ready = False
        startup_started_at = time.monotonic()

        # Check device connection state and avoid misreading the adb devices header.
        step_started_at = time.monotonic()
        try:
            state = self.adb_manager.get_device_state(self._adb_target, timeout=ADB_COMMAND_TIMEOUT)
        finally:
            self._emit_timing("adb_state", step_started_at)
        if state != 'device':
            adb_detail = getattr(self.adb_manager, "last_error", "")
            detail = f"; adb_error={adb_detail}" if isinstance(adb_detail, str) and adb_detail else ""
            self.last_error = f"Device {self._adb_target} not ready. state={state}{detail}"
            log.warning("SCRCPY_DEVICE_NOT_READY target=%s state=%s detail=%s", self._adb_target, state, self.last_error)
            return False
        log.info("SCRCPY_DEVICE_READY target=%s state=%s", self._adb_target, state)

        self.rtc_fallback_reason = None
        self.rtc = RTCBridge.select(self.adb_path, self._adb_target, self.server_version, self.stream_mode,
                                    override=self.webrtc_override)
        if self.rtc:
            step_started_at = time.monotonic()
            try:
                self.rtc.prepare()
            except Exception as exc:
                log.warning("RTC_UPSTREAM_FALLBACK stage=%s reason=%s",
                            getattr(exc, "stage", "prepare"), type(exc.__cause__ or exc).__name__)
                # Only stable reason codes cross the viewer boundary. Never send
                # a subprocess error, an ICE candidate or SDP to the browser.
                self.rtc_fallback_reason = "upstream_prepare"
                if getattr(exc, "stage", None) == "upstream_ice":
                    self.rtc_fallback_reason = (
                        "upstream_ice_timeout" if isinstance(exc.__cause__, TimeoutError) else "upstream_ice"
                    )
                self.rtc.stop()
                self.rtc = None
            finally:
                self._emit_timing("rtc_prepare", step_started_at)

        try:
            return self._start_transport(startup_started_at)
        except _RTCVideoUnavailable as exc:
            log.warning("RTC_UPSTREAM_FALLBACK stage=video_handshake reason=%s", type(exc.__cause__).__name__)
            self.last_error = str(exc)
            self.rtc_fallback_reason = "upstream_video"
            # No frame has been published: the video receiver starts only
            # after the ordered video/control socket handshake. Fully retire
            # this server/agent before reusing the instance for standard ADB.
            if not self.scrcpy_stop() or (self.android_thread and self.android_thread.is_alive()):
                return False
            self.video_socket = self.control_socket = self.android_process = self.android_thread = None
            with self._exit_notify_lock:
                self.stop = False
                self.last_error = self.unexpected_exit_reason = ""
                self._exit_notified = self._transport_ready = False
            step_started_at = time.monotonic()
            try:
                return self._start_transport(startup_started_at)
            except Exception as exc:
                return self._start_failed(exc)
            finally:
                self._emit_timing("rtc_adb_retry", step_started_at)
        except Exception as exc:
            return self._start_failed(exc)

    def _start_transport(self, startup_started_at):
        # ADB can install the forward while transferring the server. Both must
        # finish before launch or cleanup, including when one operation fails.
        def push():
            started = time.monotonic()
            try:
                return self.push_server_to_device()
            finally:
                self._emit_timing("server_push", started)

        with ThreadPoolExecutor(max_workers=1, thread_name_prefix="scrcpy-push") as worker:
            transfer = worker.submit(push)
            step_started_at = time.monotonic()
            try:
                self.setup_adb_forward()
            finally:
                self._emit_timing("adb_forward", step_started_at)
            if not transfer.result():
                raise RuntimeError(self.last_error or "failed to push scrcpy server")
        if self.stop:
            self.scrcpy_stop()
            return False
        self._android_server_started_at = time.monotonic()
        self.android_thread = Thread(target=self.start_server, daemon=True)
        self.android_thread.start()

        # Video is interactive as well as high-throughput. Keep TCP from
        # coalescing the small tail of an access unit on low-latency
        # profiles.
        step_started_at = time.monotonic()
        try:
            if self.rtc:
                # The device agent consumes scrcpy's first socket and dummy byte.
                # Only after that handshake can ADB open the control socket.
                try:
                    self.video_socket = self.rtc.connect_video()
                except OSError as exc:
                    raise _RTCVideoUnavailable("RTC agent did not open the video socket") from exc
            else:
                self.video_socket = self._connect_forward_socket(
                    receive_buffer=1024 * 1024, tcp_nodelay=True, expect_dummy=True,
                )
        finally:
            self._emit_timing("video_socket", step_started_at)
        log.info("SCRCPY_VIDEO_SOCKET_CONNECTED target=%s port=%s", self._adb_target, self.local_port)

        # control connection
        step_started_at = time.monotonic()
        try:
            self.control_socket = self._connect_forward_socket(tcp_nodelay=True)
        finally:
            self._emit_timing("control_socket", step_started_at)
        log.info("SCRCPY_CONTROL_SOCKET_CONNECTED target=%s port=%s", self._adb_target, self.local_port)

        # Do not let a process that exited during handshake become live.
        with self._exit_notify_lock:
            if self.stop or self.unexpected_exit_reason:
                raise ConnectionError(self.unexpected_exit_reason or "scrcpy stopped during startup")
            self._transport_ready = True
        self.video_thread = Thread(target=self.receive_video_data, daemon=True)
        self.control_thread = Thread(target=self.handle_control_conn, daemon=True)
        self.video_thread.start()
        self.control_thread.start()
        log.info("SCRCPY_THREADS_STARTED target=%s mode=%s", self._adb_target, self.stream_mode)
        self._emit_timing("transport_ready", startup_started_at)
        return True

    def _start_failed(self, exc):
        self.last_error = str(exc)
        log.error("SCRCPY_SOCKET_CONNECT_FAILED target=%s error=%s", self._adb_target, exc)
        self.scrcpy_stop()
        return False

    def scrcpy_stop(self):
        log.info("SCRCPY_STOP target=%s", self._adb_target)
        self.stop = True
        
        # Close socket connections safely.
        sockets_to_close = [
            ('video_socket', self.video_socket),
            ('control_socket', self.control_socket)
        ]
        
        for socket_name, sock in sockets_to_close:
            if sock:
                try:
                    sock.shutdown(socket.SHUT_RDWR)
                except (OSError, socket.error):
                    pass
                try:
                    sock.close()
                except (OSError, socket.error):
                    pass

        if self.rtc:
            self.rtc.stop()
            self.rtc = None

        # Wait for worker threads to finish.
        threads_to_join = [
            ('video_thread', self.video_thread),
            ('control_thread', self.control_thread)
        ]
        
        for thread_name, thread in threads_to_join:
            if thread and thread.is_alive():
                try:
                    thread.join(timeout=3)
                    if thread.is_alive():
                        log.warning("SCRCPY_THREAD_JOIN_TIMEOUT target=%s thread=%s", self._adb_target, thread_name)
                except Exception as e:
                    log.warning("SCRCPY_THREAD_JOIN_FAILED target=%s thread=%s error=%s", self._adb_target, thread_name, e)
            
        # Terminate the Android-side process.
        if self.android_process:
            try:
                self.android_process.terminate()
                # Give the process a moment to exit cleanly.
                try:
                    self.android_process.wait(timeout=3)
                except subprocess.TimeoutExpired:
                    log.warning("SCRCPY_ANDROID_PROCESS_KILL target=%s", self._adb_target)
                    self.android_process.kill()
            except Exception as e:
                log.warning("SCRCPY_ANDROID_PROCESS_TERM_FAILED target=%s error=%s", self._adb_target, e)
                
        if self.android_thread and self.android_thread.is_alive():
            try:
                self.android_thread.join(timeout=3)
                if self.android_thread.is_alive():
                    log.warning("SCRCPY_ANDROID_THREAD_JOIN_TIMEOUT target=%s", self._adb_target)
            except Exception as e:
                log.warning("SCRCPY_ANDROID_THREAD_JOIN_FAILED target=%s error=%s", self._adb_target, e)
            
        # Remove ADB port forwarding.
        former_port = self.local_port
        forward_cleaned = self.cleanup_adb_forward()
        if forward_cleaned:
            log.info("SCRCPY_STOPPED target=%s", self._adb_target)
        else:
            log.warning(
                "SCRCPY_STOPPED_FORWARD_CLEAN_PENDING target=%s port=%s",
                self._adb_target,
                former_port,
            )
        return forward_cleaned

    def scrcpy_send_control(self, data):
        try:
            sock = getattr(self, "control_socket", None)
            if sock is None:
                log.warning("SCRCPY_CONTROL_SEND_NO_SOCKET target=%s", self._adb_target)
                return False

            # Check whether the control socket is still connected.
            get_timeout = getattr(sock, "gettimeout", None)
            set_timeout = getattr(sock, "settimeout", None)
            previous_timeout = get_timeout() if callable(get_timeout) else None
            try:
                # A stalled device-side control reader must not retain an
                # asyncio.to_thread worker indefinitely.  Restore the
                # receive timeout after the bounded write so the control
                # reader keeps its existing blocking behavior.
                if callable(set_timeout):
                    set_timeout(SCRCPY_CONTROL_SEND_TIMEOUT_SECONDS)
                sock.sendall(_control_wire(data, self.server_version))
                return True
            except (ConnectionResetError, ConnectionAbortedError, BrokenPipeError, socket.timeout, TimeoutError) as e:
                log.warning("SCRCPY_CONTROL_SEND_LOST target=%s error=%s", self._adb_target, e)
                return False
            except Exception as e:
                log.warning("SCRCPY_CONTROL_SEND_FAILED target=%s error=%s", self._adb_target, e)
                return False
            finally:
                if callable(set_timeout):
                    try:
                        set_timeout(previous_timeout)
                    except Exception:
                        log.debug("SCRCPY_CONTROL_TIMEOUT_RESTORE_FAILED target=%s", self._adb_target)
                
        except Exception as e:
            log.warning("SCRCPY_CONTROL_SEND_UNEXPECTED target=%s error=%s", self._adb_target, e)
            return False
