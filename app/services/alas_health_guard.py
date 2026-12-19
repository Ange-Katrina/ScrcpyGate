"""Daily ALAS runtime health checks with conservative automatic recovery."""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Callable, MutableMapping
from typing import Any

from .. import alas
from ..config import env_bool, env_float
from ..config_defaults import DEFAULTS
from ..logging_config import log_event

log = logging.getLogger("webscrcpy.alas")

ALAS_HEALTH_CHECK_INTERVAL_SECONDS = 86_400.0
ALAS_HEALTH_CHECK_STARTUP_DELAY_SECONDS = 60.0
ALAS_HEALTH_CHECK_MIN_INTERVAL_SECONDS = 300.0
ALAS_HEALTH_CHECK_MAX_INTERVAL_SECONDS = 604_800.0
ALAS_HEALTH_CHECK_MAX_STARTUP_DELAY_SECONDS = 3_600.0

# Explicit failure states are always recoverable. A deliberate stop is kept
# intact unless the same configuration was observed running previously.
EXPLICITLY_UNHEALTHY_STATUSES = frozenset(
    {"error", "disconnected", "unreachable", "crashed", "failed", "startup_failed"}
)
RECOVERABLE_AFTER_RUNNING_STATUSES = frozenset({"stopped", "idle", "unknown"})
HEALTHY_STATUS = "running"


def _names_from_catalog(payload: object) -> list[str]:
    if not isinstance(payload, dict) or not payload.get("ok", False):
        return []
    names: list[str] = []
    seen: set[str] = set()
    for raw in payload.get("configs") or []:
        try:
            name = alas.sanitize_config_name(raw)
        except (TypeError, ValueError):
            continue
        if name not in seen:
            names.append(name)
            seen.add(name)
    return names


def _normal_status(result: object) -> str:
    if not isinstance(result, dict):
        return "unreachable"
    return str(result.get("status") or "unknown").strip().lower() or "unknown"


def _should_restart(status: str, previous: str | None) -> bool:
    if status in EXPLICITLY_UNHEALTHY_STATUSES:
        return True
    return status in RECOVERABLE_AFTER_RUNNING_STATUSES and previous == HEALTHY_STATUS


def check_once(
    previous_statuses: MutableMapping[str, str] | None = None,
    *,
    settings_loader: Callable[[], dict] = alas.public_settings,
    catalog_loader: Callable[[], dict] = alas.list_configs,
    status_loader: Callable[[str, bool], dict] = alas.status_for_config,
    restart_loader: Callable[[str, str], dict] = alas.control_for_config,
) -> dict[str, Any]:
    """Run one isolated health pass using injectable ALAS loaders."""

    previous = dict(previous_statuses or {})
    settings = settings_loader() or {}
    if not settings.get("enabled") or not settings.get("token_set"):
        return {
            "ok": True,
            "skipped": "disabled",
            "checked": 0,
            "restarted": [],
            "failed": [],
            "statuses": {},
        }

    try:
        catalog = catalog_loader() or {}
    except Exception as exc:  # pragma: no cover - injected failure path
        log_event(log, "ALAS_HEALTH_CATALOG_FAILED", level=logging.WARNING, error_type=type(exc).__name__)
        return {"ok": False, "skipped": "catalog_error", "checked": 0, "restarted": [], "failed": [], "statuses": {}}
    if not isinstance(catalog, dict) or not catalog.get("ok", False):
        log_event(log, "ALAS_HEALTH_CATALOG_UNAVAILABLE", level=logging.WARNING)
        return {
            "ok": False,
            "skipped": "catalog_error",
            "checked": 0,
            "restarted": [],
            "failed": [],
            # Keep the previous running baseline for the next successful pass.
            "statuses": previous,
        }
    names = _names_from_catalog(catalog)
    if not names:
        log_event(log, "ALAS_HEALTH_NO_CONFIGS", level=logging.INFO)
        return {"ok": True, "skipped": "no_configs", "checked": 0, "restarted": [], "failed": [], "statuses": {}}

    statuses: dict[str, str] = {}
    restarted: list[str] = []
    failed: list[str] = []
    for name in names:
        try:
            result = status_loader(name, False) or {}
            status = _normal_status(result)
        except Exception as exc:  # pragma: no cover - injected failure path
            status = "unreachable"
            log_event(log, "ALAS_HEALTH_STATUS_FAILED", level=logging.WARNING, config=name, error_type=type(exc).__name__)
        statuses[name] = status
        if not _should_restart(status, previous.get(name)):
            continue
        try:
            recovery = restart_loader("restart", name) or {}
        except Exception as exc:  # pragma: no cover - injected failure path
            recovery = {"ok": False}
            log_event(log, "ALAS_HEALTH_RESTART_FAILED", level=logging.WARNING, config=name, status=status, error_type=type(exc).__name__)
        if recovery.get("ok"):
            restarted.append(name)
            log_event(log, "ALAS_HEALTH_RESTART", level=logging.INFO, config=name, status=status)
        else:
            failed.append(name)
            log_event(log, "ALAS_HEALTH_RESTART_FAILED", level=logging.WARNING, config=name, status=status)

    return {"ok": not failed, "skipped": "", "checked": len(names), "restarted": restarted, "failed": failed, "statuses": statuses}


def health_check_interval_seconds() -> float:
    return env_float(
        "ALAS_HEALTH_CHECK_INTERVAL_SECONDS",
        float(DEFAULTS["ALAS_HEALTH_CHECK_INTERVAL_SECONDS"]),
        minimum=ALAS_HEALTH_CHECK_MIN_INTERVAL_SECONDS,
        maximum=ALAS_HEALTH_CHECK_MAX_INTERVAL_SECONDS,
    )


def health_check_startup_delay_seconds() -> float:
    return env_float(
        "ALAS_HEALTH_CHECK_STARTUP_DELAY_SECONDS",
        float(DEFAULTS["ALAS_HEALTH_CHECK_STARTUP_DELAY_SECONDS"]),
        minimum=0.0,
        maximum=ALAS_HEALTH_CHECK_MAX_STARTUP_DELAY_SECONDS,
    )


async def health_check_loop(state: Any) -> None:
    """Run a daily pass until the application lifecycle cancels this task."""

    if not env_bool("ALAS_HEALTH_CHECK_ENABLED", bool(DEFAULTS["ALAS_HEALTH_CHECK_ENABLED"])):
        log_event(log, "ALAS_HEALTH_DISABLED", level=logging.INFO)
        return
    delay = health_check_startup_delay_seconds()
    interval = health_check_interval_seconds()
    if delay:
        await asyncio.sleep(delay)
    while True:
        try:
            result = await asyncio.to_thread(check_once, state.alas_health_status)
            state.alas_health_status = dict(result.get("statuses") or {})
            state.alas_health_last_result = dict(result)
            log_event(
                log,
                "ALAS_HEALTH_CHECK",
                level=logging.INFO if result.get("ok") else logging.WARNING,
                checked=int(result.get("checked") or 0),
                restarted=len(result.get("restarted") or []),
                failed=len(result.get("failed") or []),
                skipped=str(result.get("skipped") or ""),
            )
        except asyncio.CancelledError:
            raise
        except Exception as exc:  # pragma: no cover - loop safety net
            log_event(log, "ALAS_HEALTH_LOOP_FAILED", level=logging.ERROR, error_type=type(exc).__name__)
        await asyncio.sleep(interval)


__all__ = [
    "ALAS_HEALTH_CHECK_INTERVAL_SECONDS",
    "ALAS_HEALTH_CHECK_STARTUP_DELAY_SECONDS",
    "EXPLICITLY_UNHEALTHY_STATUSES",
    "RECOVERABLE_AFTER_RUNNING_STATUSES",
    "check_once",
    "health_check_interval_seconds",
    "health_check_loop",
    "health_check_startup_delay_seconds",
]
