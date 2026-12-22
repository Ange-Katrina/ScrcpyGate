"""Application lifecycle and per-application runtime state.

The FastAPI entrypoint used to own these values as module globals.  Keeping
them on ``app.state`` makes app factories and isolated tests independent while
leaving the existing mirror/ADB singletons untouched.
"""

from __future__ import annotations

import asyncio
import logging
from contextlib import asynccontextmanager
from dataclasses import dataclass, field
from typing import Any, Protocol

from fastapi import FastAPI

from . import record_history, security, storage
from . import alas_visibility
from . import runtime_settings as rt
from .config_defaults import DEFAULTS
from .access_log import AccessLogWriter
from . import access_gate, geo_access, geo_updater
from .account_access import account_expiration_monitor
from .adb_monitor import adb_monitor
from .audit_dispatcher import AuditDispatcher
from .logging_config import log_event
from .mirror_manager import manager
from .mirror_record import record_registry
from .mirror_runtime import VIEWER_DISCONNECT_GRACE
from .services.alas_expiry_guard import AlasExpiryWorker
from .services.alas_health_guard import health_check_loop
from .services.push_service import push_loop


log = logging.getLogger("webscrcpy.main")
AUDIT_READ_BARRIER_TIMEOUT = 0.5
ALAS_STATUS_CACHE_TTL_SECONDS = 120
ALAS_STATUS_CACHE_MAX_ENTRIES = 256


@dataclass
class RuntimeState:
    """Mutable resources owned by one FastAPI application instance."""

    viewer_policy_lock: asyncio.Lock = field(default_factory=asyncio.Lock)
    viewer_policy_snapshot: dict | None = None
    viewer_policy_expires: float = 0.0
    audit_dispatcher: AuditDispatcher | None = None
    access_writer: AccessLogWriter | None = None
    mirror_autostop_task: asyncio.Task | None = None
    account_expiration_task: asyncio.Task | None = None
    push_task: asyncio.Task | None = None
    alas_health_task: asyncio.Task | None = None
    alas_expiry_worker: AlasExpiryWorker | None = None
    alas_health_status: dict[str, str] = field(default_factory=dict)
    alas_health_last_result: dict[str, Any] = field(default_factory=dict)
    alas_status_cache: dict[tuple[str, str, str], tuple[float, dict[str, Any]]] = field(default_factory=dict)
    alas_status_cache_ttl: int = ALAS_STATUS_CACHE_TTL_SECONDS
    alas_status_cache_max_entries: int = ALAS_STATUS_CACHE_MAX_ENTRIES


def install_runtime(app: FastAPI) -> RuntimeState:
    current = getattr(app.state, "runtime", None)
    if isinstance(current, RuntimeState):
        return current
    current = RuntimeState()
    app.state.runtime = current
    return current


class _AppConnection(Protocol):
    """Minimal Request/WebSocket shape needed to resolve app-owned runtime."""

    @property
    def app(self) -> FastAPI: ...


def runtime_for(connection: _AppConnection) -> RuntimeState:
    """Return the runtime owned by a request or WebSocket application.

    Runtime state is intentionally never shared through a process-global
    fallback.  Callers outside an application boundary must receive the
    runtime explicitly instead of silently mutating another app instance.
    """
    if connection is None:
        raise RuntimeError("application runtime is required")
    app = getattr(connection, "app", None)
    state = getattr(app, "state", None)
    runtime = getattr(state, "runtime", None)
    if not isinstance(runtime, RuntimeState):
        raise RuntimeError("application runtime is not installed")
    return runtime


def _bounded_minutes(raw: Any, default: int, maximum: int) -> int:
    """Parse a non-negative minute setting with one consistent upper bound."""
    try:
        value = int(raw)
    except Exception:
        return default
    return max(0, min(value, maximum))


async def connection_policy(connection: _AppConnection) -> dict:
    """Coalesce simultaneous grid/control policy reads without caching per-user data."""
    runtime = runtime_for(connection)
    loop = asyncio.get_running_loop()
    async with runtime.viewer_policy_lock:
        if runtime.viewer_policy_snapshot is None or loop.time() >= runtime.viewer_policy_expires:
            settings = await asyncio.to_thread(storage.get_settings, [*storage.VIEWER_STOP_SETTING_KEYS, "max_session_minutes"])
            policy = storage.viewer_stop_settings(settings)
            policy["max_session_minutes"] = _bounded_minutes(settings.get("max_session_minutes"), default=0, maximum=10080)
            runtime.viewer_policy_snapshot = policy
            runtime.viewer_policy_expires = loop.time() + 1
        return runtime.viewer_policy_snapshot


def auto_stop_minutes() -> int:
    missing = object()
    raw = storage.get_setting("auto_stop_minutes", missing)
    if raw is missing:
        raw = storage.get_setting("auto_stop_time", "15")
    return _bounded_minutes(raw, default=15, maximum=1440)


def max_session_minutes() -> int:
    """Maximum duration of one mirror session; zero means unlimited."""
    raw = storage.get_setting("max_session_minutes", "0")
    return _bounded_minutes(raw, default=0, maximum=10080)


def disconnect_stop_delay_seconds(abnormal: bool = False) -> float:
    policy = storage.viewer_stop_settings()
    if abnormal:
        return policy["disconnect_seconds"]
    return policy["unwatched_seconds"] or rt.get("MIRROR_VIEWER_DISCONNECT_GRACE", VIEWER_DISCONNECT_GRACE)


async def mirror_autostop_loop() -> None:
    async def record_autostop_audit(device_id: str, metadata: dict[str, Any]) -> None:
        """Persist one stop event without aborting the rest of a sweep."""
        try:
            await asyncio.to_thread(
                storage.record_audit_event,
                "system",
                "mirror_auto_stop",
                actor_role="system",
                outcome="success",
                target_type="device",
                target_id=device_id,
                metadata=metadata,
            )
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            # A single audit failure must not prevent other idle sessions from
            # being stopped.  Keep the device identifier out of this log.
            log_event(
                log,
                "mirror.autostop_audit_failed",
                level=logging.ERROR,
                error_type=type(exc).__name__,
            )

    loop = asyncio.get_running_loop()
    next_cleanup = 0
    while True:
        await asyncio.sleep(5)
        if loop.time() >= next_cleanup:
            next_cleanup = loop.time() + 300
            try:
                await asyncio.to_thread(record_history.purge)
            except Exception as exc:
                logging.warning("Recording cleanup failed: %s", type(exc).__name__)
        try:
            # Release expired diagnostic snapshots even with no viewers or requests.
            await asyncio.to_thread(record_registry.purge)
            seconds = await asyncio.to_thread(disconnect_stop_delay_seconds)
            stopped = await manager.stop_idle_sessions(seconds)
            for device_id in stopped:
                await record_autostop_audit(device_id, {"idle_seconds": seconds})
            session_limit = await asyncio.to_thread(max_session_minutes)
            if session_limit > 0:
                expired = await manager.stop_expired_sessions(session_limit * 60)
                for device_id in expired:
                    await record_autostop_audit(
                        device_id,
                        {"reason": "session_limit", "limit_minutes": session_limit},
                    )
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            log_event(
                log,
                "mirror.autostop_iteration_failed",
                level=logging.ERROR,
                error_type=type(exc).__name__,
            )


def persist_audit_event_checked(**event):
    result = storage.record_audit_event(**event)
    if result is None:
        raise RuntimeError("audit event persistence failed")
    return result


def persist_access_batch_checked(records: list) -> None:
    """Write one batch of visitor access records (single-writer thread only)."""
    result = storage.record_access_batch(records)
    if result is None:
        raise RuntimeError("access record persistence failed")


def persist_access_drops(total: int, last_ts: float) -> None:
    """Persist a drop delta atomically; counts remain monotonic across restarts."""
    storage.record_access_batch([], dropped=int(total), dropped_ts=int(last_ts))


def _run_storage_maintenance() -> None:
    """既有存储维护 + GEO 旧库清理（MaxMind 条款要求删除过期版本）。"""
    storage.run_storage_maintenance()
    from . import ip_ban

    ip_ban.expire_due()
    storage.prune_ban_history()
    try:
        geo_updater.cleanup_old()
    except Exception:  # pragma: no cover - 清理失败不能影响其它维护
        log.exception("GEO_OLD_DATABASE_CLEANUP_FAILED")


def revoke_expired_access_with_audit() -> set[str]:
    """Only perform authoritative local cleanup and record the expiry."""
    expired = storage.revoke_expired_access()
    for username in expired:
        try:
            user = storage.get_user(username)
            expires_at = user["expires_at"] if user else None
            storage.record_audit_event(
                "system",
                "account_expired",
                actor_role="system",
                outcome="success",
                target_type="account",
                target_id=username,
                metadata={"expires_at": expires_at},
                dedupe_key=f"account_expired:{username}:{expires_at}",
            )
        except Exception as exc:
            # Local cleanup has already committed. An audit write must not
            # prevent the connection registry from seeing the revoked user.
            log_event(log, "ACCOUNT_EXPIRY_AUDIT_FAILED", level=logging.ERROR, error_type=type(exc).__name__)
    return expired


@asynccontextmanager
async def lifespan(app: FastAPI):
    """Start and stop application-owned background resources."""
    state = install_runtime(app)
    overrides = getattr(app.state, "lifespan_overrides", {})
    dispatcher_factory = overrides.get("AuditDispatcher", AuditDispatcher)
    autostop_loop = overrides.get("mirror_autostop_loop", mirror_autostop_loop)
    expiration_monitor = overrides.get("account_expiration_monitor", account_expiration_monitor)
    revoke_expired = overrides.get("revoke_expired_access_with_audit", revoke_expired_access_with_audit)
    alas_health_loop_factory = overrides.get("alas_health_loop", health_check_loop)
    log.info("APP_STARTUP")
    from .deployment import prepare
    prepare()
    storage.init_db()
    rt.install_saved(storage.get_setting(rt.KEY))
    from .logging_config import setup_logging
    setup_logging()
    # 登录保护：读取管理后台保存的安全机制配置（未设置项回落环境变量默认值）。
    security.refresh_login_guard_config()
    # ALAS 嵌入：普通用户可见性规则由后台配置，启动时水合成内存快照（逐帧策略读取它）。
    alas_visibility.load_visibility_rules()
    dispatcher = dispatcher_factory(
        persist_audit_event_checked,
        maxsize=security.env_int("AUDIT_QUEUE_SIZE", DEFAULTS["AUDIT_QUEUE_SIZE"], 16, 65536),
    )
    state.audit_dispatcher = dispatcher
    access_writer_factory = overrides.get("AccessLogWriter", AccessLogWriter)
    access_writer = access_writer_factory(
        persist_access_batch_checked,
        on_drops=persist_access_drops,
        maxsize=security.env_int(
            "ACCESS_LOG_QUEUE_SIZE",
            DEFAULTS["ACCESS_LOG_QUEUE_SIZE"],
            64,
            65536,
        ),
    )
    state.access_writer = access_writer
    # 地域限制（GEO）：把求值器注册进网关，并让访问记录能带上国家码/库版本。
    # 策略为 off 时求值器立刻返回「不表态」，因此没有额外开销。
    access_gate.set_geo_evaluator(geo_access.evaluate)
    geo_status = geo_access.self_check()
    log_event(
        log,
        "geo_policy_loaded",
        level=logging.INFO,
        mode=geo_status["mode"],
        enforcing=geo_status["enforcing"],
        database_available=geo_status["database_available"],
        database_error=geo_status["database_error"],
    )
    # 自动更新：12 小时 + 抖动；未配置 License Key 时不启动（不产生任何外部请求）。
    geo_updater.start()
    primary_error: BaseException | None = None
    cleanup_error: BaseException | None = None
    alas_expiry_worker = state.alas_expiry_worker = AlasExpiryWorker()

    def note_cleanup_error(component: str, error: BaseException) -> None:
        nonlocal cleanup_error
        if cleanup_error is None:
            cleanup_error = error
        log_event(
            log,
            "app.cleanup_failed",
            level=logging.ERROR,
            component=component,
            error_type=type(error).__name__,
        )

    try:
        dispatcher.start()
        access_writer.start()
        await adb_monitor.start()
        state.mirror_autostop_task = asyncio.create_task(autostop_loop())
        state.account_expiration_task = asyncio.create_task(
            expiration_monitor(revoke_expired, maintenance=_run_storage_maintenance,
                               after_revoke=alas_expiry_worker.submit_many)
        )
        state.push_task = asyncio.create_task(push_loop())
        state.alas_health_task = asyncio.create_task(alas_health_loop_factory(state))
        # 登录保护：失败计数与 IP 封禁镜像到 SQLite（重启/发版不清零）。
        security.enable_login_guard_persistence()
        yield
    except BaseException as exc:
        primary_error = exc
        raise
    finally:
        log.info("APP_SHUTDOWN")
        state.alas_expiry_worker = None
        alas_expiry_worker.begin_shutdown()
        await asyncio.to_thread(security.stop_login_guard_persistence)
        tasks = (
            ("mirror_autostop", state.mirror_autostop_task),
            ("account_expiration", state.account_expiration_task),
            ("push", state.push_task),
            ("alas_health", state.alas_health_task),
        )
        state.mirror_autostop_task = None
        state.account_expiration_task = None
        state.push_task = None
        state.alas_health_task = None
        for component, task in tasks:
            if task is None:
                continue
            task.cancel()
            try:
                await task
            except asyncio.CancelledError:
                pass
            except BaseException as exc:
                note_cleanup_error(component, exc)
        try:
            if not await asyncio.to_thread(alas_expiry_worker.stop):
                log.warning("ALAS_EXPIRY_WORKER_STOP_TIMEOUT")
        except BaseException as exc:
            note_cleanup_error("alas_expiry", exc)
        try:
            await manager.stop_all()
        except BaseException as exc:
            note_cleanup_error("mirror_manager", exc)
        try:
            await adb_monitor.stop()
        except BaseException as exc:
            note_cleanup_error("adb_monitor", exc)
        state.audit_dispatcher = None
        state.access_writer = None
        try:
            stopped = await asyncio.to_thread(dispatcher.stop, 5.0)
            if not stopped:
                log.critical("AUDIT_QUEUE_STOP_TIMEOUT")
        except BaseException as exc:
            note_cleanup_error("audit_dispatcher", exc)
        try:
            # 停之前先把队列里剩下的访问记录写完（stop 会等残余条目落库）。
            stopped = await asyncio.to_thread(access_writer.stop, 5.0)
            if not stopped:
                log.critical("ACCESS_QUEUE_STOP_TIMEOUT")
        except BaseException as exc:
            note_cleanup_error("access_writer", exc)
        # GEO reader 持有文件句柄：关掉它，避免热替换库之后旧句柄占用（Windows 上会阻止replace）。
        access_gate.set_geo_evaluator(None)
        try:
            await asyncio.to_thread(geo_updater.stop)
        except BaseException as exc:  # pragma: no cover - 停止失败不影响退出
            note_cleanup_error("geo_updater", exc)
        try:
            await asyncio.to_thread(geo_access.close)
        except BaseException as exc:  # pragma: no cover - 关闭失败不影响退出
            note_cleanup_error("geo_reader", exc)
        if cleanup_error is not None and primary_error is None:
            raise cleanup_error
