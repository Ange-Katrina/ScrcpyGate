"""Central defaults for process-level deployment configuration.

This module contains data only.  It does not read the environment, touch the
filesystem, open the database, or perform startup work.  Database-backed
application settings remain owned by :mod:`app.storage`.
"""

from __future__ import annotations

from types import MappingProxyType
from typing import Final


RTC_DEFAULT_UDP_PORT: Final = 5001

DEFAULTS: Final = MappingProxyType(
    {
        # Network ADB and device monitoring.
        "ADB_PATH": "",
        "ADB_SERVER_SOCKET": "",
        "ADB_AUTOCONNECT": True,
        "ADB_HEARTBEAT_INTERVAL": 15,
        "ADB_STARTUP_PROBE_TIMEOUT": 10,
        "ADB_CONNECT_TIMEOUT": 8,
        "ADB_RECONNECT_BACKOFF": 5,
        "ADB_HEARTBEAT_CONCURRENCY": 4,
        "ADB_ROTATION_POLL_INTERVAL": 3,
        "ADB_ROTATION_RESTART_FALLBACK": False,
        # Video queues and mirror lifecycle.
        "VIDEO_QUEUE_MAXSIZE": 24,
        "VIDEO_QUEUE_SOFT_LIMIT": 8,
        "VIDEO_QUEUE_MAX_BYTES": 8 * 1024 * 1024,
        "SCRCPY_RAW_MAX_PACKET_BYTES": 24 * 1024 * 1024,
        "VIDEO_RESET_COOLDOWN": 0.75,
        "CONTROL_LEASE_VERIFY_INTERVAL": 5.0,
        "CONTROL_PERMISSION_RECHECK_INTERVAL": 5.0,
        "MIRROR_VIEWER_RESERVATION_TTL": 15.0,
        "MIRROR_VIEWER_DISCONNECT_GRACE": 5.0,
        "VIDEO_PERMISSION_RECHECK_SECONDS": 10.0,
        "VIDEO_SEND_TIMEOUT_SECONDS": 3.0,
        "MAX_VIDEO_CONNECTIONS_PER_USER": 12,
        "MIRROR_CANCEL_CLEANUP_TIMEOUT_SECONDS": 10.0,
        "EVENT_SESSION_RECHECK_SECONDS": 10.0,
        "MIRROR_RECORD_TTL_SECONDS": 900,
        "MIRROR_RECORD_UPLOAD_GRACE_SECONDS": 20,
        "MIRROR_RECORD_UPLOAD_MAX_BYTES": 2 * 1024 * 1024,
        "MIRROR_RECORD_MAX_ENTRIES": 20_000,
        "MIRROR_RECORD_MAX_PARTICIPANTS": 12,
        # scrcpy transport and socket settings.
        "SCRCPY_STREAM_MODE": "raw",
        "SCRCPY_SERVER_VERSION": "3.1",
        "SG_RTC_ENABLED": True,  # Permit existing device opt-ins, never opt in all devices.
        "SG_TURN_TRANSPORT": "auto",
        "SG_RTC_LAN_IP": "",
        "SG_RTC_PUBLIC_HOST": "",
        "SG_RTC_PUBLIC_PORT": RTC_DEFAULT_UDP_PORT,
        "SCRCPY_STREAM_HEALTH_TIMEOUT": 5.0,
        "SCRCPY_STREAM_START_RESPONSE_TIMEOUT": 0.5,
        "SCRCPY_I_FRAME_INTERVAL": 1,
        "SCRCPY_CODEC_PROBE": True,
        "SCRCPY_BITRATE_MODE": "auto",
        "SG_AUTO_UPLINK_MBPS": 10.0,
        "SG_AUTO_RATE_POLICY": "shared",
        "SCRCPY_LOW_LATENCY_ENCODER_HINTS": True,
        "SCRCPY_SERVER_LOG_LEVEL": "VERBOSE",
        "SCRCPY_SOCKET_READY_TIMEOUT": 8.0,
        "SCRCPY_ADB_COMMAND_TIMEOUT": 15.0,
        "SCRCPY_CONTROL_SEND_TIMEOUT_SECONDS": 3.0,
        "SCRCPY_SOCKET_KEEPALIVE": True,
        "SCRCPY_SOCKET_KEEPALIVE_IDLE": 30,
        "SCRCPY_SOCKET_KEEPALIVE_INTERVAL": 10,
        "SCRCPY_SOCKET_KEEPALIVE_COUNT": 3,
        "SCRCPY_RAW_MAX_NAL_BYTES": 8 * 1024 * 1024,
        "SCRCPY_RAW_MAX_FRAME_BYTES": 16 * 1024 * 1024,
        # Process-level logging.
        "LOG_LEVEL": "INFO",
        "LOG_FORMAT": "json",
        "LOG_QUEUE_SIZE": 2048,
        "LOG_MAX_BYTES": 5 * 1024 * 1024,
        "LOG_BACKUP_COUNT": 5,
        "LOG_FILE_ENABLED": True,
        "LOG_TAIL_MAX_BYTES": 2 * 1024 * 1024,
        "LOG_EXPORT_MAX_BYTES": 512 * 1024 * 1024,
        # Security and request boundaries. Database-backed settings remain in storage.
        "PUBLIC_BASE_URL": "",
        "ALLOWED_HOSTS": "",
        "ALLOWED_ORIGINS": "",
        "ALLOW_NULL_ORIGIN": False,
        "ALLOW_MISSING_WEBSOCKET_ORIGIN": False,
        "TRUST_PROXY": False,
        "TRUSTED_PROXY_IPS": "127.0.0.1,::1",
        "SESSION_COOKIE_SECURE": "",
        "ENABLE_API_DOCS": False,
        "API_REQUEST_BODY_MAX_BYTES": 1024 * 1024,
        "REQUEST_BODY_IDLE_TIMEOUT_SECONDS": 15,
        "SCRCPYGATE_WS_MAX_SIZE": 65_536,
        "ALAS_UPSTREAM_RESPONSE_MAX_BYTES": 16 * 1024 * 1024,
        "ALAS_UPSTREAM_DECOMPRESSED_MAX_BYTES": 64 * 1024 * 1024,
        "ALAS_WS_MESSAGE_MAX_BYTES": 1024 * 1024,
        "ALAS_HEALTH_CHECK_ENABLED": True,
        "ALAS_HEALTH_CHECK_INTERVAL_SECONDS": 86400.0,
        "ALAS_HEALTH_CHECK_STARTUP_DELAY_SECONDS": 60.0,
        "ALAS_POLICY_MAX_DEPTH": 128,
        "ALAS_POLICY_MAX_NODES": 20_000,
        "ALAS_POLICY_REGISTRY_MAX_ENTRIES": 16_384,
        "GEO_UPDATE_ENABLED": True,
        "GEO_UPDATE_INTERVAL_HOURS": 12,
        "GEO_UPDATE_JITTER_SECONDS": 1800.0,
        "AUDIT_QUEUE_SIZE": 512,
        "ACCESS_LOG_QUEUE_SIZE": 4096,
        "AUDIT_MAX_ROWS": 100_000,
        "AUDIT_ALERT_MAX_ROWS": 20_000,
        "VIEWER_WATCH_RETENTION_DAYS": 180,
        # Password and session policy.
        "MIN_PASSWORD_LENGTH": 12,
        "PASSWORD_PBKDF2_ITERATIONS": 310_000,
        "SESSION_IDLE_HOURS": 12,
        "SESSION_MAX_DAYS": 7,
        "REMEMBER_USER_DAYS": 30,
        "REMEMBER_ADMIN_DAYS": 7,
        "REMEMBER_ENABLED": True,
        "MAX_SESSIONS_PER_USER": 5,
        "SESSION_LIST_LIMIT": 200,
        "INITIAL_ADMIN_PASSWORD": "",
        "SCRCPYGATE_ADMIN_PASSWORD_FILE": "true",
        # Container-local defaults. Compose overrides the data path with /app/data.
        "WEB_SCRCPY_DATA_DIR": "data",
        "WEB_SCRCPY_INTERNAL_BIND": "0.0.0.0",
        "WEB_SCRCPY_INTERNAL_PORT": 5000,
        "WEB_SCRCPY_PORT": 5000,
    }
)


__all__ = ["DEFAULTS"]
