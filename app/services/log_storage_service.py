"""On-demand sizes and snapshot-checked deletion of retired runtime logs."""
from contextlib import closing
import hashlib
import re
import sqlite3
import stat

from .. import logging_config, storage
from .log_export_service import LogExportError, _export_slot


def _inventory():
    base = logging_config.LOG_FILE
    active = 0
    rotated = []
    digest = hashlib.sha256()
    if base.parent.exists():
        for path in sorted(base.parent.iterdir()):
            if not re.fullmatch(re.escape(base.name) + r"(?:\.[0-9]+)?", path.name):
                continue
            info = path.lstat()
            if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1:
                continue
            if path == base:
                active = info.st_size
            else:
                rotated.append((path, info))
                digest.update(repr((path.name, info.st_dev, info.st_ino, info.st_mtime_ns, info.st_size)).encode())
    return {
        "active_bytes": active,
        "rotated_bytes": sum(info.st_size for _, info in rotated),
        "segments": sorted(int(path.suffix[1:]) for path, _ in rotated if len(path.suffix) <= 7),
        "rotated_count": len(rotated),
        "snapshot": digest.hexdigest(),
    }, rotated


def disk_usage():
    with logging_config.lock_runtime_files():
        result, _ = _inventory()
    # Physical SQLite pages for the tables and indexes, excluding free pages and WAL.
    try:
        with closing(storage.readonly_db_connect()) as conn:
            row = conn.execute("""
                SELECT coalesce(sum(CASE WHEN s.tbl_name IN ('access_records', 'access_ip_summary')
                                         THEN 0 ELSE d.pgsize END), 0),
                       coalesce(sum(CASE WHEN s.tbl_name IN ('access_records', 'access_ip_summary')
                                         THEN d.pgsize ELSE 0 END), 0)
                FROM sqlite_master s JOIN dbstat d ON d.name = s.name
                WHERE s.tbl_name IN ('audit_log', 'audit_alerts', 'audit_integrity_state',
                                     'access_records', 'access_ip_summary')
            """).fetchone()
            result["audit_bytes"], result["access_bytes"] = row
    except (sqlite3.Error, OSError):
        result["audit_bytes"] = result["access_bytes"] = None
    return result


def clean_retired(snapshot):
    if not _export_slot.acquire(blocking=False):
        raise LogExportError("日志正在导出或清理，请稍后重试")
    try:
        with logging_config.lock_runtime_files():
            current, files = _inventory()
            if current["snapshot"] != snapshot:
                raise LogExportError("历史日志已变化，请重新检测后确认")
            result = {"removed": 0, "removed_bytes": 0, "failed": 0}
            for path, info in files:
                try:
                    latest = path.lstat()
                    if latest != info or latest.st_mtime_ns != info.st_mtime_ns:
                        result["failed"] += 1
                        continue
                    path.unlink()
                    result["removed"] += 1
                    result["removed_bytes"] += info.st_size
                except OSError:
                    result["failed"] += 1
            return result
    finally:
        _export_slot.release()
