"""Small, injectable environment readers for process-level configuration.

The readers preserve the existing ScrcpyGate rules: invalid numeric values
fall back to their field default, bounded values are clamped, and boolean
values accept the same truthy spellings used by the existing modules.  The
optional mapping argument makes parsing tests independent from the host
process environment.
"""

from __future__ import annotations

import os
import math
from collections.abc import Mapping
from typing import TypeVar


_T = TypeVar("_T")
_TRUE_VALUES = frozenset({"1", "true", "yes", "on"})


def _raw(name: str, environ: Mapping[str, str] | None) -> str | None:
    source = os.environ if environ is None else environ
    return source.get(name)


def env_str(
    name: str,
    default: str = "",
    *,
    environ: Mapping[str, str] | None = None,
    strip: bool = True,
    empty_is_default: bool = False,
) -> str:
    raw = _raw(name, environ)
    if raw is None:
        return default
    value = raw.strip() if strip else raw
    if empty_is_default and not value:
        return default
    return value


def env_bool(name: str, default: bool = False, *, environ: Mapping[str, str] | None = None) -> bool:
    raw = _raw(name, environ)
    if raw is None:
        return default
    return raw.strip().lower() in _TRUE_VALUES


def env_int(
    name: str,
    default: int,
    *,
    minimum: int | None = None,
    maximum: int | None = None,
    environ: Mapping[str, str] | None = None,
) -> int:
    raw = _raw(name, environ)
    try:
        value = int(raw or default) if raw is not None else default
    except (TypeError, ValueError, OverflowError):
        value = default
    if minimum is not None:
        value = max(minimum, value)
    if maximum is not None:
        value = min(maximum, value)
    return value


def env_float(
    name: str,
    default: float,
    *,
    minimum: float | None = None,
    maximum: float | None = None,
    environ: Mapping[str, str] | None = None,
) -> float:
    raw = _raw(name, environ)
    try:
        value = float(raw.strip() or default) if raw is not None else default
    except (TypeError, ValueError, OverflowError):
        value = default
    if not math.isfinite(value):
        value = default
    if minimum is not None:
        value = max(minimum, value)
    if maximum is not None:
        value = min(maximum, value)
    return value


__all__ = ["env_bool", "env_float", "env_int", "env_str"]
