"""Read-only ALAS binding projections.

This module owns the query and row-shaping side of ALAS bindings.  Database
initialization and all mutating transactions remain in :mod:`app.storage`.
The connection factory is injected so this module cannot create a second
database singleton or import the compatibility facade.
"""

from __future__ import annotations

import sqlite3
from collections.abc import Callable

from .storage_types import AlasConfigDeviceConflict


ConnectionFactory = Callable[[], sqlite3.Connection]


def binding_payload(row: sqlite3.Row | dict | None) -> dict | None:
    """Convert one binding row to the stable public projection."""
    if not row:
        return None
    payload = {
        "username": row["username"],
        "config_name": row["config_name"],
        "device_id": row["device_id"] if "device_id" in row.keys() else None,
        "can_run": bool(row["can_run"]),
        "can_edit": bool(row["can_edit"]),
        "is_default": bool(row["is_default"]),
        "updated_at": int(row["updated_at"]),
    }
    if "role" in row.keys():
        payload["role"] = row["role"]
    if "device_name" in row.keys():
        payload["device_name"] = row["device_name"] or ""
    return payload


def config_name_key(value: object) -> str:
    """配置名称去除首尾空白后按小写比较，每个用户独立授权。"""
    return str(value or "").strip().lower()


def binding_row(conn: sqlite3.Connection, username: str, config_name: str) -> sqlite3.Row | None:
    return conn.execute(
        "SELECT username, config_name, is_default, device_id "
        "FROM user_alas_configs WHERE username=? AND config_key=?",
        (username, config_name_key(config_name)),
    ).fetchone()


def check_shared_device(conn: sqlite3.Connection, username: str, config_name: str, device_id: str | None) -> None:
    """Run inside the same write transaction as the binding change."""
    if device_id and conn.execute(
        "SELECT 1 FROM user_alas_configs WHERE config_key=? AND username<>? "
        "AND device_id IS NOT NULL AND device_id<>? LIMIT 1",
        (config_name_key(config_name), username, device_id),
    ).fetchone():
        raise AlasConfigDeviceConflict(config_name)


def get_user_alas_binding(
    username: str,
    config_name: str,
    device_id: str | None = None,
    *,
    connect: ConnectionFactory,
) -> dict | None:
    params: list[str] = [(username or "").strip(), config_name_key(config_name)]
    device_filter = ""
    if device_id is not None:
        device_filter = " AND device_id=?"
        params.append((device_id or "").strip())
    with connect() as conn:
        row = conn.execute(
            f"""
            SELECT uac.*,d.name AS device_name
            FROM user_alas_configs uac
            LEFT JOIN devices d ON d.id=uac.device_id
            WHERE uac.username=? AND uac.config_key=?{device_filter}
            """,
            params,
        ).fetchone()
    return binding_payload(row)


def get_alas_binding_by_config(
    config_name: str,
    device_id: str | None = None,
    *,
    connect: ConnectionFactory,
) -> dict | None:
    params: list[str] = [config_name_key(config_name)]
    device_filter = ""
    if device_id is not None:
        device_filter = " AND uac.device_id=?"
        params.append((device_id or "").strip())
    with connect() as conn:
        row = conn.execute(
            f"""
            SELECT uac.*,u.role,d.name AS device_name
            FROM user_alas_configs uac
            JOIN users u ON u.username=uac.username
            LEFT JOIN devices d ON d.id=uac.device_id
            WHERE uac.config_key=?{device_filter}
            """,
            params,
        ).fetchone()
    return binding_payload(row)


def get_user_alas_config(
    username: str,
    device_id: str | None = None,
    *,
    connect: ConnectionFactory,
) -> dict | None:
    params: list[str] = [(username or "").strip()]
    device_filter = ""
    if device_id is not None:
        device_filter = " AND device_id=?"
        params.append((device_id or "").strip())
    with connect() as conn:
        row = conn.execute(
            f"""
            SELECT uac.*,d.name AS device_name
            FROM user_alas_configs uac
            LEFT JOIN devices d ON d.id=uac.device_id
            WHERE uac.username=?{device_filter}
            ORDER BY uac.is_default DESC,uac.config_name
            LIMIT 1
            """,
            params,
        ).fetchone()
    return binding_payload(row)


def list_user_alas_bindings(
    username: str | None = None,
    device_id: str | None = None,
    *,
    connect: ConnectionFactory,
) -> list[dict]:
    params: list[str] = []
    clauses: list[str] = []
    if username is not None:
        clauses.append("uac.username=?")
        params.append((username or "").strip())
    if device_id is not None:
        clauses.append("uac.device_id=?")
        params.append((device_id or "").strip())
    where = f"WHERE {' AND '.join(clauses)}" if clauses else ""
    with connect() as conn:
        rows = conn.execute(
            f"""
            SELECT uac.username,u.role,uac.config_name,uac.device_id,d.name AS device_name,
                   uac.can_run,uac.can_edit,uac.is_default,uac.updated_at
            FROM user_alas_configs uac
            JOIN users u ON u.username=uac.username
            LEFT JOIN devices d ON d.id=uac.device_id
            {where}
            ORDER BY uac.username,uac.is_default DESC,uac.config_name
            """,
            params,
        ).fetchall()
    return [binding_payload(row) for row in rows]


def list_user_alas_configs(*, connect: ConnectionFactory) -> list[dict]:
    with connect() as conn:
        rows = conn.execute(
            """
            WITH ranked_bindings AS (
                SELECT uac.*,
                       ROW_NUMBER() OVER (
                           PARTITION BY uac.username
                           ORDER BY uac.is_default DESC,uac.config_name
                       ) AS binding_rank
                FROM user_alas_configs uac
            )
            SELECT u.username,u.role,rb.config_name,rb.device_id,d.name AS device_name,
                   rb.can_run,rb.can_edit,rb.is_default,rb.updated_at
            FROM users u
            LEFT JOIN ranked_bindings rb
                   ON rb.username=u.username AND rb.binding_rank=1
            LEFT JOIN devices d ON d.id=rb.device_id
            ORDER BY u.username
            """
        ).fetchall()
    return [
        {
            "username": row["username"],
            "role": row["role"],
            "config_name": str(row["config_name"] or ""),
            "device_id": row["device_id"],
            "device_name": str(row["device_name"] or ""),
            "can_run": bool(row["can_run"]),
            "can_edit": bool(row["can_edit"]),
            "is_default": bool(row["is_default"]),
            "updated_at": int(row["updated_at"] or 0),
        }
        for row in rows
    ]


__all__ = [
    "AlasConfigDeviceConflict",
    "binding_payload",
    "config_name_key",
    "binding_row",
    "check_shared_device",
    "get_user_alas_binding",
    "get_alas_binding_by_config",
    "get_user_alas_config",
    "list_user_alas_bindings",
    "list_user_alas_configs",
]
