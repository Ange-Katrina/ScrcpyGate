"""Admin-managed runtime overrides. Only allowlisted fields enter the live snapshot."""
import hashlib
import ipaddress
import json
import logging
import os
import re
from pathlib import Path

from .config import env_bool, env_int, env_float

from .config_defaults import DEFAULTS, RTC_DEFAULT_UDP_PORT

KEY = "runtime_options_v1"
# Each admin page edits its own part of the existing runtime snapshot.
PAGE_GROUPS = {
    "quality": ("encoder", "transport", "adb"),
    "security": ("sessions",),
    "site": ("login",),
    "logs": ("logs",),
}
# group, Chinese label, English label, choices or inclusive numeric bounds
FIELDS = {
    "REMEMBER_ENABLED": ("sessions", "允许保持登录", "Allow persistent login", None),
    "SESSION_IDLE_HOURS": ("sessions", "普通登录空闲时限（小时）", "Idle timeout (hours)", (1, 168)),
    "SESSION_MAX_DAYS": ("sessions", "普通登录最长时间（天）", "Maximum session (days)", (1, 90)),
    "REMEMBER_USER_DAYS": ("sessions", "用户保持登录（天）", "User persistence (days)", (1, 365)),
    "REMEMBER_ADMIN_DAYS": ("sessions", "管理员保持登录（天）", "Admin persistence (days)", (1, 90)),
    "MAX_SESSIONS_PER_USER": ("sessions", "每人会话上限（0 不限）", "Sessions per user (0 unlimited)", (0, 500)),
    "site_title": ("login", "站点名称", "Site name", 40),
    "login_notice": ("login", "登录公告", "Login notice", 240),
    "show_version": ("login", "显示版本号", "Show version", None),
    "SCRCPY_BITRATE_MODE": ("encoder", "码率模式", "Bitrate mode", ["auto", "cbr", "vbr"]),
    "SG_AUTO_UPLINK_MBPS": ("encoder", "自动档每台设备上行预算 (Mbps)", "Auto uplink budget per device (Mbps)", (0.5, 1000)),
    "SG_AUTO_RATE_POLICY": ("encoder", "自动档反馈策略（共享 / 控制者优先）", "Auto feedback (shared / controller first)", ["shared", "controller_first"]),
    "max_mbps": ("encoder", "码率上限 (Mbps)", "Bitrate ceiling (Mbps)", (0.1, 10)),
    "SCRCPY_I_FRAME_INTERVAL": ("encoder", "关键帧间隔 (秒)", "Keyframe interval (s)", (1, 60)),
    "SCRCPY_LOW_LATENCY_ENCODER_HINTS": ("encoder", "低延迟提示", "Low latency hints", None),
    "SCRCPY_CODEC_PROBE": ("adb", "自动检测编码能力", "Probe encoder capabilities", None),
    "cache_seconds": ("adb", "能力缓存 (秒)", "Capability cache (s)", (60, 604800)),
    "retry_seconds": ("adb", "探测失败重试间隔 (秒)", "Probe retry interval (s)", (10, 86400)),
    "probe_timeout": ("adb", "探测执行超时 (秒)", "Probe execution timeout (s)", (1, 30)),
    "ADB_AUTOCONNECT": ("adb", "自动连接", "Auto-connect", None),
    "ADB_HEARTBEAT_INTERVAL": ("adb", "心跳间隔 (秒)", "Heartbeat (s)", (3, 3600)),
    "ADB_CONNECT_TIMEOUT": ("adb", "连接超时 (秒)", "Connection timeout (s)", (2, 60)),
    "ADB_RECONNECT_BACKOFF": ("adb", "重连退避 (秒)", "Reconnect backoff (s)", (1, 300)),
    "ADB_HEARTBEAT_CONCURRENCY": ("adb", "并发检测数", "Concurrent checks", (1, 32)),
    "ADB_ROTATION_RESTART_FALLBACK": ("adb", "转屏重启兼容模式", "Rotation restart fallback", None),
    "ADB_ROTATION_POLL_INTERVAL": ("adb", "转屏轮询 (秒，0 关闭)", "Rotation poll (s, 0 disables)", (0, 60)),
    "SG_RTC_ENABLED": ("transport", "WebRTC 全局开关", "WebRTC master switch", None),
    "SG_TURN_TRANSPORT": ("transport", "Cloudflare TURN 中转", "Cloudflare TURN relay", ["off", "auto", "tls"]),
    "SG_RTC_LAN_IP": ("transport", "网关内网 IPv4", "Gateway LAN IPv4", 15),
    "SG_RTC_PUBLIC_HOST": ("transport", "WebRTC 公网地址", "WebRTC public address", 253),
    "SG_RTC_PUBLIC_PORT": ("transport", "公网 UDP 端口", "Public UDP port", (1, 65535)),
    "VIDEO_QUEUE_MAXSIZE": ("transport", "队列容量 (项)", "Queue capacity", (8, 256)),
    "VIDEO_QUEUE_SOFT_LIMIT": ("transport", "软限制 (项，0 跟随容量)", "Soft limit (0 uses capacity)", (0, 255)),
    "VIDEO_QUEUE_MAX_BYTES": ("transport", "队列字节上限", "Queue byte limit", (262144, 67108864)),
    "MAX_VIDEO_CONNECTIONS_PER_USER": ("transport", "每用户视频连接上限", "Video connections per user", (1, 128)),
    "VIDEO_SEND_TIMEOUT_SECONDS": ("transport", "视频发送超时 (秒)", "Send timeout (s)", (1, 60)),
    "VIDEO_RESET_COOLDOWN": ("transport", "重置冷却 (秒)", "Reset cooldown (s)", (0.1, 60)),
    "SCRCPY_STREAM_START_RESPONSE_TIMEOUT": ("transport", "启动等待 (秒)", "Startup wait (s)", (0.25, 30)),
    "MIRROR_VIEWER_DISCONNECT_GRACE": ("transport", "断线宽限 (秒)", "Disconnect grace (s)", (1, 600)),
    "LOG_LEVEL": ("logs", "应用日志级别", "Application log level", ["DEBUG", "INFO", "WARNING", "ERROR"]),
    "SCRCPY_SERVER_LOG_LEVEL": ("logs", "设备端日志级别（下次起流）", "Device log level (next stream)", ["VERBOSE", "DEBUG", "INFO", "WARN", "ERROR"]),
    "LOG_FILE_ENABLED": ("logs", "写入日志文件", "File logging", None),
    "LOG_MAX_BYTES": ("logs", "单文件字节上限", "Log file byte limit", (262144, 1073741824)),
    "LOG_BACKUP_COUNT": ("logs", "日志备份份数", "Rotated files", (1, 50)),
    "VIEWER_WATCH_RETENTION_DAYS": ("logs", "观看记录保留天数（0 永久）", "Watch history days (0 forever)", (0, 3650)),
}
BASE = {**DEFAULTS, "site_title": "ScrcpyGate", "login_notice": "", "show_version": True, "max_mbps": 10.0, "cache_seconds": 86400, "retry_seconds": 300, "probe_timeout": 4}
COMPOSE_DEFAULTS = {"VIDEO_QUEUE_SOFT_LIMIT": 0, "MAX_VIDEO_CONNECTIONS_PER_USER": 4}
_inherited = {}
_sources = {}
shadowed = []
_live = {}


def environment_value(name):
    """Resolve the scoped Compose override without erasing a service env_file value."""
    if name in ("SG_AUTO_UPLINK_MBPS", "SG_RTC_ENABLED", "SG_RTC_TARGET",
                "SG_RTC_LAN_IP", "SG_RTC_PUBLIC_HOST", "SG_RTC_PUBLIC_PORT"):
        key = "AUTO_UPLINK_MBPS" if name == "SG_AUTO_UPLINK_MBPS" else name
        tagged = os.getenv("SCRCPYGATE_COMPOSE_" + key, "")
        if tagged.startswith("set:"):
            return tagged[4:].strip()
    return os.getenv(name, "").strip()


def _read_yaml(path):
    import yaml

    class SettingsLoader(yaml.SafeLoader):
        def compose_node(self, parent, index):
            if self.check_event(yaml.AliasEvent):
                raise ValueError("Configuration aliases are unsupported")
            return super().compose_node(parent, index)

        def construct_mapping(self, node, deep=False):
            mapping = super().construct_mapping(node, deep)
            if len(mapping) != len(node.value):
                raise ValueError("Duplicate configuration key")
            return mapping

    with Path(path).open("rb") as stream:
        data = stream.read(65537)
    if len(data) > 65536:
        raise ValueError("Runtime configuration exceeds 64 KiB")
    try:
        groups = yaml.load(data, Loader=SettingsLoader)
    except (yaml.YAMLError, RecursionError) as exc:
        mark = getattr(exc, "problem_mark", None)
        location = f" at line {mark.line + 1}" if mark else ""
        raise ValueError("Invalid runtime YAML" + location) from None
    if not isinstance(groups, dict):
        raise ValueError("Expected runtime configuration groups")
    values = {}
    for group, entries in groups.items():
        if group not in {field[0] for field in FIELDS.values()} or not isinstance(entries, dict):
            raise ValueError(f"Invalid configuration group: {group}")
        if group == "transport":
            entries.pop("SCRCPY_SERVER_VERSION", None)
        for name, value in entries.items():
            if name not in FIELDS or FIELDS[name][0] != group:
                raise ValueError(f"Unsupported setting: {group}.{name}")
            values[name] = value
    return values


def load_defaults():
    """Read deployment defaults before installing the database snapshot."""
    global _inherited, _sources
    path = os.getenv("SCRCPYGATE_CONFIG_FILE", "").strip()
    configured = _read_yaml(path) if path else {}
    inherited = dict(COMPOSE_DEFAULTS) if env_bool("SCRCPYGATE_COMPOSE_DEFAULTS") else {}
    sources = dict.fromkeys(inherited, "compose")
    inherited.update(configured)
    sources.update(dict.fromkeys(configured, "yaml"))
    for name in FIELDS:
        if name in DEFAULTS and environment_value(name):
            inherited.pop(name, None)
            sources[name] = "env"
    validate(configured, inherited=inherited)
    for name, source in sources.items():
        if source == "env" and FIELDS[name][0] == "sessions":
            inherited[name] = _fallback(name, inherited)
    _inherited, _sources = inherited, sources
    shadowed[:] = sorted(k for k in configured if sources[k] == "env")


def install_saved(raw):
    # A YAML limit must never silently discard unrelated saved overrides.
    install(decode(raw, strict="yaml" in _sources.values()))


def get(name, fallback):
    return _live.get(name, fallback)


def webrtc_enabled():
    return not env_bool("SCRCPYGATE_WS_ONLY", False) and get("SG_RTC_ENABLED", _fallback("SG_RTC_ENABLED"))


def turn_transport():
    # An invalid deployment setting must never silently enable paid relay.
    name = "SG_TURN_TRANSPORT"
    return get(name, environment_value(name).lower() or _fallback(name))


def rtc_udp_port():
    # The listener must agree with the Docker mapping. Unlike DNAT, changing
    # it requires a deployment change, never an in-flight admin form edit.
    raw = os.getenv("SG_RTC_UDP_PORT", "").strip()
    if not raw:
        return RTC_DEFAULT_UDP_PORT
    if not re.fullmatch(r"[0-9]{1,5}", raw) or not 1 <= int(raw) <= 65535:
        raise ValueError("SG_RTC_UDP_PORT")
    return int(raw)


def rtc_addresses():
    current = _live
    return {key: current[name] if name in current else _fallback(name) for key, name in (
        ("lan", "SG_RTC_LAN_IP"), ("public", "SG_RTC_PUBLIC_HOST"), ("public_port", "SG_RTC_PUBLIC_PORT"),
    )}


def _valid_rtc_address(value, *, allow_dns):
    if not value:
        return True
    try:
        ip = ipaddress.IPv4Address(value)
    except ipaddress.AddressValueError:
        labels = value.split(".")
        return (allow_dns and len(labels) >= 2 and not labels[-1].isdigit()
                and all(re.fullmatch(r"[a-zA-Z0-9](?:[a-zA-Z0-9-]{0,61}[a-zA-Z0-9])?", s) for s in labels))
    return not (ip.is_multicast or ip.is_loopback or ip.is_link_local or ip.is_reserved or ip.packed[0] == 0)


def _fallback(name, inherited=None):
    defaults = _inherited if inherited is None else inherited
    if name in defaults:
        return defaults[name]
    default = BASE[name]
    raw = environment_value(name) if name in DEFAULTS else ""
    if not raw:
        return rtc_udp_port() if name == "SG_RTC_PUBLIC_PORT" else default
    if isinstance(default, bool):
        return env_bool(name, default, environ={name: raw})
    if isinstance(default, str):
        if isinstance(FIELDS[name][3], int):
            return raw
        # Enum values retain their declared casing (vbr, controller_first, INFO).
        return next((v for v in FIELDS[name][3] if v.casefold() == raw.casefold()), default)
    read = env_float if isinstance(default, float) else env_int
    value = read(name, default, environ={name: raw})
    minimum, maximum = FIELDS[name][3]
    if name in {"LOG_MAX_BYTES", "LOG_BACKUP_COUNT", "VIEWER_WATCH_RETENTION_DAYS", "ADB_HEARTBEAT_CONCURRENCY"}:
        value = min(maximum, value)
    return max(minimum, value)


def validate(values, device=False, *, inherited=None):
    if not isinstance(values, dict):
        raise ValueError("Invalid settings")
    for name, value in values.items():
        if device and name == "webrtc":
            if type(value) is not bool:
                raise ValueError(name)
            continue
        if name not in FIELDS or (device and FIELDS[name][0] != "encoder"):
            raise ValueError("Unsupported setting")
        rule = FIELDS[name][3]
        if rule is None:
            valid = type(value) is bool
        elif isinstance(rule, int):
            valid = isinstance(value, str) and len(value) <= rule and (name != "site_title" or bool(value.strip()))
            if valid and name in ("SG_RTC_LAN_IP", "SG_RTC_PUBLIC_HOST"):
                valid = _valid_rtc_address(value, allow_dns=name == "SG_RTC_PUBLIC_HOST")
        elif isinstance(rule, list):
            valid = value in rule
        else:
            valid = (type(value) is int or (type(BASE[name]) is float and type(value) is float)) and rule[0] <= value <= rule[1]
        if not valid:
            raise ValueError(name)
    if {"VIDEO_QUEUE_MAXSIZE", "VIDEO_QUEUE_SOFT_LIMIT"} & values.keys():
        def effective(name):
            if inherited is not None:
                return _fallback(name, inherited)
            return values.get(name, _fallback(name))

        if effective("VIDEO_QUEUE_SOFT_LIMIT") >= effective("VIDEO_QUEUE_MAXSIZE"):
            raise ValueError("VIDEO_QUEUE_SOFT_LIMIT < VIDEO_QUEUE_MAXSIZE")
    if "SCRCPY_STREAM_START_RESPONSE_TIMEOUT" in values and values["SCRCPY_STREAM_START_RESPONSE_TIMEOUT"] > health_timeout():
        raise ValueError("SCRCPY_STREAM_START_RESPONSE_TIMEOUT")
    return values


def health_timeout():
    from .mirror_runtime import STREAM_HEALTH_TIMEOUT
    return max(0.25, STREAM_HEALTH_TIMEOUT)


def decode(raw, device=False, *, strict=False):
    try:
        values = json.loads(raw or "{}")
        if not device and isinstance(values, dict):
            values.pop("SCRCPY_SERVER_VERSION", None)
        return validate(values, device)
    except (ValueError, TypeError):
        if strict:
            raise ValueError("Saved runtime settings conflict with deployment defaults") from None
        logging.getLogger(__name__).warning("Invalid saved runtime settings, using defaults")
        return {}


def key(device_id):
    return KEY + ":" + device_id if device_id else KEY


def revision(raw):
    return hashlib.sha256(raw.encode()).hexdigest()


def page_fields(area, device=False):
    if area not in PAGE_GROUPS or (device and area != "quality"):
        raise ValueError("Invalid settings area")
    groups = ("encoder",) if device else PAGE_GROUPS[area]
    names = {name for name, spec in FIELDS.items() if spec[0] in groups}
    if device:
        names.add("webrtc")
    return names


def page_snapshot(values, names, area, device_id):
    # Bind a draft to its page and device, even if both have empty overrides.
    # An edit on another page does not invalidate this page's draft.
    selected = {key: value for key, value in values.items() if key in names}
    return selected, revision(json.dumps([area, device_id, selected], sort_keys=True))


def describe(raw, device_id, address=None, *, area=""):
    from .rtc_bridge import RTCBridge

    values = decode(raw, bool(device_id), strict=bool(area))
    if area:
        names = page_fields(area, bool(device_id))
        values, version = page_snapshot(values, names, area, device_id)
    else:
        version = revision(raw)
    fields = []
    if device_id:
        target = address or device_id
        fields.append(dict(name="webrtc", group="encoder", kind="bool", rule=None,
                           zh="WebRTC 视频（5.1 · raw）", en="WebRTC video (5.1 · raw)",
                           default=RTCBridge.device_enabled(target), global_enabled=webrtc_enabled(),
                           source="env" if environment_value("SG_RTC_TARGET") else "default"))
    for name, (group, zh, en, rule) in FIELDS.items():
        if area and name not in names:
            continue
        if device_id and group != "encoder":
            continue
        default = _fallback(name)
        source = _sources.get(name, "env" if name in DEFAULTS and environment_value(name) else "default")
        if device_id:
            default = get(name, default)
            source = "global"
        if name == "SCRCPY_STREAM_START_RESPONSE_TIMEOUT":
            rule = (rule[0], min(rule[1], health_timeout()))
            default = min(default, health_timeout())
        fields.append(dict(name=name, group=group, zh=zh, en=en, default=default, source=source,
                           kind=type(BASE[name]).__name__, rule=rule))
    from .deployment import diagnostics
    result = dict(fields=fields, values=values, revision=version,
                  diagnostics=diagnostics() if not device_id and area in ("", "site") else [])
    if not device_id and area == "quality":
        result["rtc_helpers_available"] = RTCBridge.helpers_available()
        result["ws_only"] = env_bool("SCRCPYGATE_WS_ONLY", False)
        from . import rtc_turn

        result["turn_configured"] = rtc_turn.configured()
        result["rtc_udp_port"] = rtc_udp_port()
    if area:
        result["area"] = area
    return result


def install(values):
    global _live
    previous = _live
    _live = {**_inherited, **values}
    if any(group == "adb" and previous.get(name) != _live.get(name)
           for name, (group, *_) in FIELDS.items()):
        from .adb_monitor import adb_monitor
        adb_monitor.refresh_settings()


def encoder_options(device_id):
    from . import storage
    from .video_options import bandwidth_preset_value, network_limit_mbps
    settings = storage.get_settings([key(device_id), "video_bandwidth_profile", "video_bandwidth_preset"])
    device = decode(settings.get(key(device_id)), True)
    tier = bandwidth_preset_value(settings.get("video_bandwidth_profile") or settings.get("video_bandwidth_preset"))
    network = network_limit_mbps(tier)
    current = _live
    options = {n: device.get(n, current.get(n, _fallback(n))) for n, spec in FIELDS.items() if spec[0] == "encoder"}
    # An absent override inherits the deployment's exact ADB target.
    options["webrtc"] = device.get("webrtc")
    options["auto_rate"] = tier == "auto"
    global_limit = current.get("max_mbps", 10)
    options["limit_source"] = "device" if options["max_mbps"] < global_limit else "global"
    options["max_mbps"] = min(options["max_mbps"], global_limit)
    if network is not None and network < options["max_mbps"]:
        options.update(max_mbps=network, limit_source="network")
    return options
