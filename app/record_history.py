"""Bounded, admin-only mirror diagnostics. No raw packets, SDP or request bodies."""
import json
import logging
import math
import re
import sqlite3
import time
from contextlib import closing

from . import storage

KEEP = 7 * 86400
MAX_BATCH = 64
MAX_BYTES = 64 * 1024 * 1024
METRICS = frozenset("""
seconds receivedMbps receivedFps decodedFps presentedFps browserDropped rtcDropped rttMs
lossPercent rtpPacketsLost jitterMs bufferMs freezes freezeMs decodeMs pli nack targetMs
elapsed_ms fps mbps sequence last_fed retry bytes width height waited_ms count
displayGapMs nominalMs receiveGapMs publishGapMs processMs mseAheadMs callbackLagMs
gatewayFrames gatewayAgeMs gatewayGapMs gatewayGapAgeMs gatewayWorkMs gatewaySeq sourcePtsGapMs
probeRttMs windowMs ageMs statsAgeMs openGapMs
""".split())
TAGS = {"stage", "route", "reason", "media", "rtc_route", "rtc_fallback_reason", "issue", "event",
        "phase", "device_to_gateway_video", "transport", "ice_path"}


def project(entries):
    if not isinstance(entries, list) or len(entries) > MAX_BATCH:
        raise ValueError
    rows = []
    for item in entries:
        if not isinstance(item, dict):
            raise ValueError
        seq, stamp, kind = item.get("seq"), item.get("t"), item.get("kind")
        if (type(seq) is not int or not 0 < seq < 2**53 or type(stamp) is not int or not 0 < stamp < 10**14
                or not isinstance(kind, str) or not re.fullmatch(r"[a-zA-Z0-9_-]{1,64}", kind)):
            raise ValueError
        data = item.get("data")
        fields = {}
        if isinstance(data, dict):
            for key, value in data.items():
                if key in METRICS and type(value) in (int, float) and -1e15 < value < 1e15 and math.isfinite(value):
                    fields[key] = value
                if key in TAGS and isinstance(value, str) and re.fullmatch(r"[a-zA-Z0-9_+ /·-]{1,64}", value):
                    fields[key] = value
        level = item.get("level")
        rows.append((seq, stamp, kind, level if level in ("error", "warn") else "info",
                     json.dumps(fields, ensure_ascii=False, separators=(",", ":"))))
    return rows


def connect():
    db = sqlite3.connect(storage.DATA_DIR / "mirror-history.sqlite3", timeout=3)
    db.row_factory = sqlite3.Row
    db.execute("PRAGMA foreign_keys=ON")
    db.executescript("""
        CREATE TABLE IF NOT EXISTS deleted(sid TEXT PRIMARY KEY, until REAL);
        CREATE TABLE IF NOT EXISTS sessions (
          id TEXT PRIMARY KEY, device TEXT, owner TEXT, started REAL, expires REAL, stopped REAL, size INTEGER DEFAULT 0);
        CREATE TABLE IF NOT EXISTS seats (
          sid TEXT REFERENCES sessions ON DELETE CASCADE, seat TEXT, username TEXT, ip TEXT,
          joined REAL, updated REAL, status TEXT, PRIMARY KEY(sid,seat));
        CREATE TABLE IF NOT EXISTS events (
          sid TEXT, seat TEXT, stream TEXT, seq INTEGER, stamp INTEGER, kind TEXT, level TEXT, data TEXT,
          PRIMARY KEY(sid,seat,stream,seq), FOREIGN KEY(sid,seat) REFERENCES seats ON DELETE CASCADE);
    """)
    return db


def trim(db, now):
    db.execute("DELETE FROM sessions WHERE started < ?", (now - KEEP,))
    used = 0
    for index, row in enumerate(db.execute("SELECT id,size FROM sessions ORDER BY started DESC").fetchall()):
        used += row["size"]
        if index >= 100 or used > MAX_BYTES:
            db.execute("DELETE FROM sessions WHERE id=?", (row["id"],))


def purge():
    if (storage.DATA_DIR / "mirror-history.sqlite3").exists():
        with closing(connect()) as db, db:
            db.execute("DELETE FROM deleted WHERE until<=?", (time.time(),))
            db.execute("DELETE FROM sessions WHERE started < ?", (time.time() - KEEP,))


def append(meta, ip, stream, rows, status):
    now = time.time()
    sid, seat = meta["id"], meta["seat"]
    with closing(connect()) as db, db:
        db.execute("BEGIN IMMEDIATE")
        if db.execute("SELECT 1 FROM deleted WHERE sid=?", (sid,)).fetchone():
            raise ValueError
        db.execute("INSERT OR IGNORE INTO sessions(id,device,owner,started,expires) VALUES(?,?,?,?,?)",
                   (sid, meta["device"], meta["owner"], meta["started"], meta["expires"]))
        if meta["stopped"]:
            db.execute("UPDATE sessions SET stopped=? WHERE id=?", (meta["stopped"], sid))
        db.execute("""INSERT INTO seats VALUES(?,?,?,?,?,?,?) ON CONFLICT(sid,seat) DO UPDATE SET
                   updated=excluded.updated,ip=excluded.ip,status=excluded.status
                   WHERE seats.status!='left'""",
                   (sid, seat, meta["username"], ip, now, now, status))
        size = db.execute("SELECT size FROM sessions WHERE id=?", (sid,)).fetchone()[0]
        added = 0
        for seq, stamp, kind, level, data in rows:
            added += db.execute("INSERT OR IGNORE INTO events VALUES(?,?,?,?,?,?,?,?)",
                                (sid, seat, stream, seq, stamp, kind, level, data)).rowcount * (len(data.encode()) + 256)
        if size + added > 8 * 1024 * 1024:
            raise ValueError
        db.execute("UPDATE sessions SET size=size+? WHERE id=?", (added, sid))
        trim(db, now)
        if not db.execute("SELECT 1 FROM sessions WHERE id=?", (sid,)).fetchone():
            raise ValueError
    return {"ok": True, "saved_at": now}


def finish(sid, seat=None):
    try:
        _finish(sid, seat)
    except sqlite3.Error as exc:
        logging.warning("Recording status save failed: %s", type(exc).__name__)


def _finish(sid, seat):
    with closing(connect()) as db, db:
        if seat is None:
            db.execute("UPDATE sessions SET stopped=? WHERE id=? AND stopped IS NULL", (time.time(), sid))
        else:
            db.execute("UPDATE seats SET status='left',updated=? WHERE sid=? AND seat=?", (time.time(), sid, seat))


def history(device, sid="", offset=0, *, snapshot=False):
    now = time.time()
    with closing(connect()) as db:
        # sqlite3 does not start a transaction for SELECT by default. Pin the
        # session, per-seat counts and events to the same committed revision.
        if sid:
            db.execute("BEGIN")
        sessions = [dict(row) for row in db.execute(
            """SELECT id,owner,started,expires,stopped FROM sessions WHERE device=? AND started>=?
               AND (?='' OR id=?) ORDER BY started DESC LIMIT 100""", (device, now-KEEP, sid, sid))]
        for item in sessions:
            seats = [dict(row) for row in db.execute(
                """SELECT s.seat,s.username,s.ip,s.joined,s.updated,s.status,count(e.seq) AS entries,
                   count(CASE WHEN e.level IN ('warn','error') THEN 1 END) AS issues
                   FROM seats s LEFT JOIN events e ON s.sid=e.sid AND s.seat=e.seat
                   WHERE s.sid=? GROUP BY s.seat ORDER BY s.joined""", (item["id"],))]
            item["seats"] = seats
            item["last"] = max((s["updated"] for s in seats), default=item["started"])
            item["duration"] = max(0, int((item["stopped"] or item["last"]) - item["started"]))
        result = {"sessions": sessions}
        if sid and sessions:
            # append() already caps one session at 8 MiB. An export reads it in
            # one pass, even if a peer concurrently backfills earlier timestamps.
            limit, start = (-1, 0) if snapshot else (301, offset)
            events = [dict(row) for row in db.execute(
                """SELECT seat,stamp AS t,kind,level,data FROM events WHERE sid=?
                   ORDER BY stamp,rowid LIMIT ? OFFSET ?""", (sid, limit, start))]
            result["more"] = not snapshot and len(events) > 300
            result["events"] = events if snapshot else events[:300]
    # Release the read transaction before decoding or serializing the response.
    for event in result.get("events", ()):
        event["data"] = json.loads(event["data"])
    return result


def export_json(device, sid):
    if not sid:
        return None
    result = history(device, sid, snapshot=True)
    if not result["sessions"]:
        return None
    return json.dumps({"session": result["sessions"][0], "events": result["events"]},
                      ensure_ascii=False, separators=(",", ":")).encode()


def delete(device, sid):
    with closing(connect()) as db, db:
        now = time.time()
        removed = db.execute("DELETE FROM sessions WHERE device=? AND id=? AND (stopped IS NOT NULL OR expires<=?)",
                             (device, sid, now)).rowcount
        if removed:
            # A final checkpoint can outlive deletion during the short upload grace period.
            db.execute("INSERT INTO deleted VALUES(?,?)", (sid, now + 3600))
        return bool(removed)
