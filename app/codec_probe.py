"""Best-effort AVC capability discovery. Run only in an ADB worker thread."""
import hashlib
import json
import logging
import re
import secrets
import sqlite3
import time
from contextlib import closing
from pathlib import Path

from adb_manager import ADBManager
from . import runtime_settings as rt
from . import storage_core

log = logging.getLogger("webscrcpy.codec")
JAR = Path(__file__).with_name("codec") / "codec-probe.jar"
CACHE_SECONDS = 86400


def parse_report(raw: str) -> dict:
    data = json.loads(raw)
    if not re.fullmatch(r"[a-zA-Z0-9_.-]{1,160}", data["name"]):
        raise ValueError("invalid encoder name")
    lo, hi = data["min"], data["max"]
    if type(lo) is not int or type(hi) is not int or not 0 < lo <= hi <= 2147483647:
        raise ValueError("invalid bitrate range")
    sizes = data.get("sizes", {})
    return {
        "name": data["name"], "min": lo, "max": hi,
        "cbr": data.get("cbr") is True, "vbr": data.get("vbr") is True,
        "hardware": data.get("hardware") if type(data.get("hardware")) is bool else None,
        "sizes": {k: v for k, v in sizes.items()
                  if re.fullmatch(r"(1280x720|720x1280|1920x1080|1080x1920)@(24|30|60)", k)
                  and type(v) is bool},
    }


def _cache(key, report=None):
    # Disposable cache, independent of application migrations and backups.
    with closing(sqlite3.connect(storage_core.DATA_DIR / "codec-cache.db", timeout=0.3)) as db, db:
        db.execute("CREATE TABLE IF NOT EXISTS avc (id TEXT PRIMARY KEY, expires INTEGER, report TEXT)")
        if report is None:
            row = db.execute("SELECT report FROM avc WHERE id=? AND expires>?", (key, time.time())).fetchone()
            return parse_report(row[0]) if row else None
        db.execute("DELETE FROM avc WHERE expires<=?", (time.time(),))
        db.execute("INSERT OR REPLACE INTO avc VALUES (?,?,?)",
                   (key, int(time.time()) + rt.get("cache_seconds", CACHE_SECONDS), json.dumps(report)))


def discover(device_id: str, target: str, force: bool = False) -> dict | None:
    try:
        adb = ADBManager()

        def run(*args, timeout=2):
            ok, output = adb._run_adb_command(list(args), device_id=target, timeout=timeout)
            if not ok:
                raise RuntimeError("ADB probe failed")
            return output.strip()

        fingerprint = run("shell", "getprop", "ro.build.fingerprint")
        key = hashlib.sha256(json.dumps([device_id, target, fingerprint]).encode() + JAR.read_bytes() + str(rt.get("cache_seconds", CACHE_SECONDS)).encode()).hexdigest()
        if fingerprint and not force:
            try:
                cached = _cache(key)
                if cached:
                    return cached
            except (sqlite3.Error, ValueError, TypeError, KeyError, AttributeError):
                log.warning("CODEC_CACHE_READ_FAILED device=%s", device_id)
        remote = "/data/local/tmp/scrcpygate-" + secrets.token_hex(8) + ".jar"
        try:
            run("push", str(JAR), remote)
            run("shell", "chmod", "444", remote)
            raw = run("shell", "CLASSPATH=" + remote, "app_process", "/", "CodecProbe", timeout=rt.get("probe_timeout", 4))
            report = parse_report(raw.splitlines()[-1])
        finally:
            adb._run_adb_command(["shell", "rm", "-f", remote], device_id=target, timeout=2)
        if fingerprint:
            try:
                _cache(key, report)
            except sqlite3.Error:
                log.warning("CODEC_CACHE_WRITE_FAILED device=%s", device_id)
        return report
    except Exception as exc:
        log.warning("CODEC_PROBE_UNAVAILABLE device=%s reason=%s", device_id, type(exc).__name__)
        return None


def supported_limits(report: dict | None, size: int, fps: int, *, retry: bool = False) -> tuple[int, int]:
    """Choose a long-edge cap without assuming a portrait or landscape capture.

    The probe tests only two 16:9 shapes. An unsupported portrait mode is
    not evidence against landscape (and vice versa). Do not extrapolate a
    rejection to untested sizes, rates or unlimited FPS on the first try.
    """
    sizes = (report or {}).get("sizes", {})
    if not sizes or size < 1280 or (fps and fps < 24):
        return size, fps

    def orientations(width, rate):
        height = width * 9 // 16
        return (sizes.get(f"{width}x{height}@{rate}"), sizes.get(f"{height}x{width}@{rate}"))

    requested = orientations(size, fps)
    if not retry and requested != (False, False):
        return size, fps

    # Prefer spatial detail over frame rate when an actual limit is known.
    for width in (1920, 1280):
        for rate in (60, 30, 24):
            if width > size or (fps and rate > fps):
                continue
            if True in orientations(width, rate):
                return width, rate

    # Some emulators report no valid sizes at all. Only use the unverified
    # compatibility mode after a real startup failure, never on probe data alone.
    if retry and False in requested:
        return 960, 24
    return size, fps


def resolve(report: dict | None, requested: int, mode: str) -> dict:
    """Respect the administrative target even if the device minimum exceeds it."""
    usable = report and report["min"] <= requested and report["max"] >= 100000
    return {
        "name": report["name"] if usable else "",
        "bitrate": min(requested, report["max"]) if usable else requested,
        "mode": mode if usable and mode in ("cbr", "vbr") and report[mode] else "auto",
        "max": report["max"] if usable else None,
        "hardware": report["hardware"] if usable else None,
    }
