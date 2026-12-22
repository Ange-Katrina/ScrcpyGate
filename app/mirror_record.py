"""多观看端「投屏记录」协同。

管理员在工作台点「投屏记录」时可选
  - 单端记录：只记录本浏览器（既有行为，纯本地，不经服务端）；
  - 多端记录：邀请**同一台设备**的其他观看端一起记录，其他端弹窗确认后，
    管理员停止记录后，各参与端上传自己的记录。发起端在短暂的收件窗口内拉取并确认，
    即使视频 WebSocket 满了或重连，也不会把尚未收到的记录当成已送达。
    完整上传仅在内存短时中继。勾选邀请模式另存限期诊断摘要，详见 record_history。

设计要点：
  - 会话与参与者状态都在内存里（TTL 由 MIRROR_RECORD_TTL_SECONDS 控制），
    上传窗口只在「停止后 MIRROR_RECORD_UPLOAD_GRACE_SECONDS 秒」内开放；
  - 已接受的上传内容保留客户端提供的字段，
    服务端只做结构校验、深拷贝与体积/条数上限兜底，字段与未知键一律保留；
  - 每个席位只暂存一份有界的快照。浏览器确认后删除快照，只保留幂等收据；
    截止后也会释放快照，未确认的记录并不算送达。
"""

from __future__ import annotations

import hashlib
import json
import logging
import os
import secrets
import threading
import time
from dataclasses import dataclass, field
from typing import Any

log = logging.getLogger("webscrcpy.mirror")


def _bounded_float(name: str, default: str, minimum: float, maximum: float) -> float:
    try:
        value = float(os.environ.get(name, default) or default)
    except (TypeError, ValueError):
        value = float(default)
    return max(minimum, min(maximum, value))


def _bounded_int(name: str, default: str, minimum: int, maximum: int) -> int:
    try:
        value = int(os.environ.get(name, default) or default)
    except (TypeError, ValueError):
        value = int(default)
    return max(minimum, min(maximum, value))


RECORD_TTL_SECONDS = _bounded_float("MIRROR_RECORD_TTL_SECONDS", "900", 60.0, 3600.0)
RECORD_UPLOAD_GRACE_SECONDS = _bounded_float("MIRROR_RECORD_UPLOAD_GRACE_SECONDS", "20", 2.0, 300.0)
# 完整记录不裁剪字段，所以上限只作为防滥用兜底；真超了会明确报错并提示调大环境变量。
RECORD_UPLOAD_MAX_BYTES = _bounded_int(
    "MIRROR_RECORD_UPLOAD_MAX_BYTES", str(2 * 1024 * 1024), 32768, 16 * 1024 * 1024
)
RECORD_MAX_ENTRIES = _bounded_int("MIRROR_RECORD_MAX_ENTRIES", "20000", 50, 200000)
RECORD_MAX_PARTICIPANTS = _bounded_int("MIRROR_RECORD_MAX_PARTICIPANTS", "12", 1, 64)
# Submission keeps the existing window. A separate short drain window lets the
# original initiator recover accepted bytes after a transient disconnect.
RECORD_DELIVERY_GRACE_SECONDS = 60
RECORD_PENDING_SESSION_MAX_BYTES = 24 * 1024 * 1024
RECORD_PENDING_MAX_BYTES = 32 * 1024 * 1024

STATE_INVITED = "invited"
STATE_ACCEPTED = "accepted"
STATE_DECLINED = "declined"
STATE_UPLOADED = "uploaded"
STATE_LEFT = "left"
STATE_UNAVAILABLE = "unavailable"


@dataclass
class RecordUpload:
    id: str
    digest: bytes = field(repr=False)
    snapshot: bytes | None = field(repr=False)
    size: int
    entries: int
    received_at: float
    offered_to: str = ""
    confirmation_proof: bytes = field(default=b"", repr=False)

    def result(self) -> dict[str, Any]:
        return {"ok": True, "upload_id": self.id, "pending": self.snapshot is not None,
                "delivered": self.snapshot is None, "bytes": self.size, "entries": self.entries}


@dataclass
class RecordResumeWaiter:
    client_id: str
    notified: bool = False


@dataclass
class RecordParticipant:
    client_id: str
    username: str
    state: str = STATE_INVITED
    responded_at: float = 0.0
    uploaded_at: float = 0.0
    # 浏览器稳定设备标识 + 是否暂时离线（关闭投屏/切走页面不等于退出记录）。
    browser_id: str = ""
    away: bool = False
    participant_id: str = ""
    resume_token: str = field(default="", repr=False)
    login_scope: bytes = field(default=b"", repr=False)
    resume_waiter: RecordResumeWaiter | None = field(default=None, repr=False)
    upload: RecordUpload | None = field(default=None, repr=False)

    def public(self) -> dict[str, Any]:
        return {
            "client_id": self.client_id,
            "participant_id": self.participant_id or self.client_id,
            "browser_id": self.browser_id,
            "username": self.username,
            "state": self.state,
            "responded": self.responded_at > 0,
            "uploaded": self.uploaded_at > 0,
            "upload_pending": self.upload is not None and self.upload.snapshot is not None,
            "away": self.away,
        }


@dataclass
class RecordSession:
    id: str
    device_id: str
    initiator_client_id: str
    initiator_username: str
    created_at: float
    expires_at: float
    initiator_scope: bytes = field(repr=False)
    initiator_browser_id: str = field(repr=False)
    receive_token: str = field(repr=False)
    initiator_resume_waiter: RecordResumeWaiter | None = field(default=None, repr=False)
    selective: bool = False
    pending_terminals: set[tuple[str, bytes]] = field(default_factory=set, repr=False)
    pending_users: set[str] = field(default_factory=set, repr=False)
    pending_bytes: int = 0
    participants: dict[str, RecordParticipant] = field(default_factory=dict)
    stopped: bool = False
    stopped_at: float = 0.0
    upload_deadline: float = 0.0

    def public(self) -> dict[str, Any]:
        return {
            "session": self.id,
            "device_id": self.device_id,
            "initiator": self.initiator_username,
            # 哪个观看端发起的：前端据此区分「主端（可停止）」与「副端（只能参与/退出）」。
            # 同一个管理员账号在多台设备上同时打开页面时，这个字段是唯一的判据。
            "initiator_client_id": self.initiator_client_id,
            "selective": self.selective,
            "remaining_seconds": max(1, int(self.expires_at - time.time())),
            "created_at": int(self.created_at),
            "expires_at": int(self.expires_at),
            "stopped": self.stopped,
            "upload_deadline": int(self.upload_deadline) if self.upload_deadline else 0,
            "participants": [item.public() for item in self.participants.values()],
        }


def validate_timeline(raw: Any) -> tuple[bytes | None, str]:
    """Keep the complete JSON value, serialized once for bounded mailbox storage."""
    if not isinstance(raw, dict) or not isinstance(raw.get("entries"), list):
        return None, "record_invalid_payload"
    if len(raw["entries"]) > RECORD_MAX_ENTRIES:
        return None, "record_too_many_entries"
    try:
        return json.dumps(
            raw, sort_keys=True, separators=(",", ":"), ensure_ascii=False, default=str, allow_nan=False
        ).encode("utf-8"), ""
    except (TypeError, ValueError, RecursionError):
        return None, "record_invalid_payload"


class MirrorRecordRegistry:
    """内存态的「多端投屏记录」会话表。"""

    def __init__(self) -> None:
        self._sessions: dict[str, RecordSession] = {}
        self._pending_bytes = 0
        self._lock = threading.RLock()

    # ---- 内部工具 ----

    @staticmethod
    def _device_session(device_id: str) -> Any:
        from .mirror_manager import manager

        return manager.sessions.get(device_id)

    def _purge_locked(self, now: float) -> None:
        expired = [key for key, item in self._sessions.items() if item.expires_at <= now]
        for key in expired:
            self._pending_bytes -= self._sessions.pop(key).pending_bytes
            log.info("MIRROR_RECORD_EXPIRED session=%s", key)

    def purge(self) -> None:
        with self._lock:
            self._purge_locked(time.time())

    def _find_for_device_locked(self, device_id: str, now: float) -> RecordSession | None:
        self._purge_locked(now)
        for item in self._sessions.values():
            if item.device_id == device_id and not item.stopped:
                return item
        return None

    def _recent_stopped_locked(self, device_id: str, now: float) -> RecordSession | None:
        """刚停止、还在上传窗口内的最近一次会话。"""
        candidates = [
            item
            for item in self._sessions.values()
            if item.device_id == device_id and item.stopped and item.upload_deadline > now
        ]
        if not candidates:
            return None
        return max(candidates, key=lambda item: item.stopped_at)

    def _clients_locked(self, device_id: str) -> dict[str, Any]:
        session = self._device_session(device_id)
        clients = getattr(session, "clients", None) if session else None
        return clients if isinstance(clients, dict) else {}

    @staticmethod
    def _abandoned_invite(participant: RecordParticipant, clients: dict[str, Any]) -> bool:
        if (participant.state != STATE_INVITED or participant.responded_at or participant.resume_token
                or participant.login_scope or participant.upload is not None or participant.resume_waiter is not None):
            return False
        current = clients.get(participant.client_id)
        return current is None or getattr(current, "terminated", False)

    @classmethod
    def _room_for_invite_locked(cls, record: RecordSession, clients: dict[str, Any]) -> tuple[bool, list[str]]:
        """Free leftover abandoned invitations on admission pressure."""
        occupied = len(record.pending_users) + len(record.pending_terminals) + sum(
            p.state in (STATE_INVITED, STATE_ACCEPTED) or (p.upload is not None and p.upload.snapshot is not None)
            for p in record.participants.values()
        )
        if occupied < RECORD_MAX_PARTICIPANTS:
            return True, []
        removed = []
        for client_id, participant in tuple(record.participants.items()):
            if not cls._abandoned_invite(participant, clients):
                continue
            del record.participants[client_id]
            removed.append(client_id)
            occupied -= 1
            if occupied < RECORD_MAX_PARTICIPANTS:
                break
        return occupied < RECORD_MAX_PARTICIPANTS, removed

    @staticmethod
    def _trim_declines_locked(record: RecordSession) -> list[str]:
        # A decline does not occupy an active seat. Preserve a bounded public
        # history; the live connection separately remembers its own decision.
        declined = sorted(
            (p for p in record.participants.values() if p.state in (STATE_DECLINED, STATE_LEFT) and p.upload is None),
            key=lambda p: p.responded_at,
        )
        removed = [p.client_id for p in declined[:-RECORD_MAX_PARTICIPANTS]]
        for client_id in removed:
            del record.participants[client_id]
        return removed

    def _update_initiator_roster_locked(
        self, record: RecordSession, clients: dict[str, Any], participant: dict[str, Any] | None,
        removed: list[str],
    ) -> None:
        self._queue_initiator_notice_locked(record, clients, {
            "type": "record_participant", "session": record.id, "participant": participant,
            "removed_client_ids": removed,
        })

    def _queue_initiator_notice_locked(
        self, record: RecordSession, clients: dict[str, Any], notice: dict[str, Any],
    ) -> bool:
        target = clients.get(record.initiator_client_id)
        if target is None:
            return False
        # Use the same owner-loop channel for roster snapshots and deltas,
        # whether the mutation came from an HTTP worker or that loop itself.
        owner_loop = getattr(self._device_session(record.device_id), "loop", None)
        if owner_loop is None:
            return self._push_notice(target, notice)
        if owner_loop.is_closed():
            return False
        owner_loop.call_soon_threadsafe(self._push_notice, target, notice)
        return True

    @staticmethod
    def _push_notice(client: Any, payload: dict[str, Any]) -> bool:
        pusher = getattr(client, "push_notice", None)
        if not callable(pusher):
            return False
        try:
            return bool(pusher(payload))
        except Exception:  # noqa: BLE001 - 通知失败不能影响主流程
            log.exception("MIRROR_RECORD_NOTICE_FAILED type=%s", payload.get("type"))
            return False

    @staticmethod
    def _actor_scope(actor_session: str) -> bytes:
        return hashlib.sha256(actor_session.encode("ascii")).digest() if actor_session and actor_session.isascii() else b""

    @staticmethod
    def _browser_id(client: Any) -> str:
        return str(getattr(client, "browser_id", "") or "")[:64]

    @classmethod
    def terminal_key(cls, client):
        from .security import session_cookie_name

        cookie = getattr(client.websocket, "cookies", {}).get(session_cookie_name(), "")
        return client.username, cls._actor_scope(cookie)

    @classmethod
    def _login_scope(cls, client: Any, actor_session: str) -> bytes:
        # Video handshake already authenticates its cookie; HTTP routes authenticate
        # theirs separately. Public browser IDs alone never establish consent scope.
        from .security import session_cookie_name

        if not actor_session or not actor_session.isascii() or getattr(client, "terminated", False):
            return b""
        cookies = getattr(getattr(client, "websocket", None), "cookies", {})
        if cookies.get(session_cookie_name()) != actor_session:
            return b""
        return cls._actor_scope(actor_session)

    @classmethod
    def _owner_matches(cls, record: RecordSession, client: Any, username: str, actor_session: str, token: str) -> bool:
        return (
            record.initiator_username == username == getattr(client, "username", None)
            and not getattr(client, "grid_view", False)
            and record.initiator_scope == cls._login_scope(client, actor_session)
            and record.initiator_browser_id == cls._browser_id(client)
            and len(token) == 43 and token.isascii() and secrets.compare_digest(record.receive_token, token)
        )

    @staticmethod
    def _expires_in_ms(record: RecordSession, now: float) -> int:
        return max(0, int(1000 * (record.expires_at - now)))

    @staticmethod
    def _participant_resume_deadline(record: RecordSession, participant: RecordParticipant) -> float:
        # A staged snapshot still has a receipt to recover after submissions close.
        if record.stopped and participant.upload is None:
            return min(record.expires_at, record.upload_deadline)
        return record.expires_at

    @classmethod
    def _live_resume_waiter(
        cls, clients: dict[str, Any], client_id: str, username: str, browser_id: str, scope: bytes,
    ) -> Any:
        from .security import session_cookie_name

        target = clients.get(client_id) if client_id else None
        if (target is None or not scope or target.username != username or cls._browser_id(target) != browser_id
                or getattr(target, "grid_view", False)):
            return None
        cookies = getattr(getattr(target, "websocket", None), "cookies", {})
        return target if cls._login_scope(target, cookies.get(session_cookie_name(), "")) == scope else None

    @classmethod
    def _preferred_resume_waiter(
        cls, clients: dict[str, Any], waiter: RecordResumeWaiter | None, target: Any, scope: bytes,
    ) -> RecordResumeWaiter:
        if waiter is not None:
            previous = cls._live_resume_waiter(clients, waiter.client_id, target.username, cls._browser_id(target), scope)
            if previous is target or (previous is not None and previous.watch_since > target.watch_since):
                # An older HTTP request can arrive after a newer authenticated
                # socket. Keep a late release directed to the newer connection.
                return waiter
        return RecordResumeWaiter(str(target.id))

    def notify_resume_waiters_stopped(self, device_id: str, session_id: str) -> None:
        """Inform an authenticated provisional viewer of cutoff, without transferring the seat."""
        with self._lock:
            self._purge_locked(time.time())
            record = self._sessions.get(session_id)
            if record is None or record.device_id != device_id or not record.stopped:
                return
            clients = self._clients_locked(device_id)
            targets = [
                self._live_resume_waiter(clients, p.resume_waiter.client_id, p.username, p.browser_id, p.login_scope)
                for p in record.participants.values() if p.state == STATE_ACCEPTED and p.resume_waiter is not None
            ]
        for target in targets:
            if target is not None and not target.queue.full():
                self._push_notice(target, {"type": "record_resume_stopped", "session": session_id,
                                           "client_id": target.id, "role": "participant"})

    # ---- 对外操作 ----

    def online(self, device_id):
        return [c for c in list(self._clients_locked(device_id).values())
                if not getattr(c, "grid_view", False) and not getattr(c, "terminated", False)]

    def pending_terminals(self, device_id):
        with self._lock:
            record = self._find_for_device_locked(device_id, time.time())
            return set(record.pending_terminals) if record else set()

    def invite(self, device_id, sid, owner, username, actor_session, targets, accounts, terminals=()):
        with self._lock:
            now = time.time()
            record = self._find_for_device_locked(device_id, now)
            clients = self._clients_locked(device_id)
            if not record or record.id != sid or not record.selective:
                return {"error": "record_session_missing"}
            if (record.initiator_client_id != owner or username != record.initiator_username
                    or record.initiator_scope != self._login_scope(clients.get(owner), actor_session)):
                return {"error": "record_not_initiator"}
            live = {c.id: c for c in self.online(device_id)}
            delivered = []
            for cid in dict.fromkeys(targets):
                client = live.get(cid)
                if (not client or cid == owner or cid in record.participants
                        or getattr(client, "declined_record_session", "") == sid):
                    continue
                room, removed = self._room_for_invite_locked(record, clients)
                if not room:
                    break
                if client.queue.full() or not self._push_notice(client, {
                    "type": "record_invite", "session": sid, "client_id": cid, "initiator": username,
                    "expires_at": int(record.expires_at), "ttl_seconds": int(record.expires_at - now),
                    "selective": True,
                }):
                    continue
                participant = RecordParticipant(cid, client.username, browser_id=self._browser_id(client))
                record.participants[cid] = participant
                delivered.append(cid)
                self._update_initiator_roster_locked(record, clients, participant.public(), removed)
            reserved = []
            for terminal in dict.fromkeys(terminals):
                if terminal in record.pending_terminals or not terminal[1]:
                    continue
                room, removed = self._room_for_invite_locked(record, clients)
                if removed:
                    self._update_initiator_roster_locked(record, clients, None, removed)
                if not room:
                    break
                record.pending_terminals.add(terminal)
                reserved.append(terminal)
            occupied = len(record.pending_terminals) + sum(
                p.state in (STATE_ACCEPTED, STATE_INVITED) for p in record.participants.values()
            )
            pending = []
            for account in dict.fromkeys(accounts):
                if occupied + len(record.pending_users) >= RECORD_MAX_PARTICIPANTS:
                    break
                if account not in record.pending_users and account not in {c.username for c in live.values()}:
                    record.pending_users.add(account)
                    pending.append(account)
            return {"session": record.public(), "delivered": len(delivered), "pending": pending,
                    "reserved": reserved}

    def release_pending(self, sid, accounts, terminals=()):
        with self._lock:
            record = self._sessions.get(sid)
            if record:
                record.pending_users.difference_update(accounts)
                record.pending_terminals.difference_update(terminals)

    def checkpoint(self, device_id, sid, cid, username, actor_session):
        with self._lock:
            now = time.time()
            self._purge_locked(now)
            record = self._sessions.get(sid)
            client = self._clients_locked(device_id).get(cid)
            scope = self._login_scope(client, actor_session)
            if (not record or not record.selective or record.device_id != device_id or not scope
                    or client.username != username or (record.stopped and now >= record.upload_deadline)):
                return None
            if cid == record.initiator_client_id and record.initiator_scope == scope and username == record.initiator_username:
                seat = "owner"
            else:
                p = record.participants.get(cid)
                if (not p or p.username != username or p.state not in (STATE_ACCEPTED, STATE_UPLOADED)
                        or p.login_scope != scope or p.away):
                    return None
                seat = p.participant_id or cid
            return {"id": sid, "seat": seat, "username": username, "device": device_id,
                    "owner": record.initiator_username, "started": record.created_at,
                    "expires": record.created_at + RECORD_TTL_SECONDS, "stopped": record.stopped_at}

    def start(
        self, device_id: str, initiator_client_id: str, initiator_username: str, *, actor_session: str,
        selective: bool = False,
    ) -> dict[str, Any]:
        now = time.time()
        normalized_client = str(initiator_client_id or "").strip()
        if not normalized_client:
            return {"ok": False, "error": "record_client_required"}
        session = self._device_session(device_id)
        clients = getattr(session, "clients", None) if session else None
        if not session or not isinstance(clients, dict) or not clients:
            return {"ok": False, "error": "record_no_viewers"}
        initiator = clients.get(normalized_client)
        scope = self._login_scope(initiator, actor_session)
        if (not scope or str(getattr(initiator, "username", "")) != initiator_username
                or getattr(initiator, "grid_view", False)):
            return {"ok": False, "error": "record_client_required"}
        with self._lock:
            existing = self._find_for_device_locked(device_id, now)
            if existing is not None:
                return {"ok": False, "error": "record_session_exists", "session": existing.public()}
            record = RecordSession(
                id=secrets.token_urlsafe(24),
                device_id=device_id,
                initiator_client_id=normalized_client,
                initiator_username=initiator_username,
                created_at=now,
                expires_at=now + RECORD_TTL_SECONDS,
                initiator_scope=scope,
                initiator_browser_id=self._browser_id(initiator),
                selective=selective,
                receive_token=secrets.token_urlsafe(32),
            )
            # 宫格观看端不参与投屏记录（用户要求）：宫格一路多端，混进单画面的时间线
            # 只会互相干扰。
            others = [
                client
                for cid, client in clients.items()
                if (not selective and cid != normalized_client and not getattr(client, "grid_view", False)
                    and not getattr(client, "terminated", False))
            ]
            others.sort(key=lambda item: str(getattr(item, "connected_at", 0)))
            for client in others[:RECORD_MAX_PARTICIPANTS]:
                record.participants[str(client.id)] = RecordParticipant(
                    client_id=str(client.id),
                    username=str(getattr(client, "username", "")),
                    browser_id=str(getattr(client, "browser_id", "") or "")[:64],
                )
            self._sessions[record.id] = record
            invited = list(record.participants.values())
        base_notice = {
            "type": "record_invite",
            "session": record.id,
            "initiator": initiator_username,
            "expires_at": int(record.expires_at),
            "ttl_seconds": int(RECORD_TTL_SECONDS),
        }
        delivered = 0
        for participant in invited:
            client = clients.get(participant.client_id)
            # 带上被邀请端自己的 client_id：宫格视图里一个页面同时有多个观看端，
            # 响应时必须知道是哪一个收到了邀请。
            notice = dict(base_notice, client_id=participant.client_id)
            if client is not None and self._push_notice(client, notice):
                delivered += 1
        log.info(
            "MIRROR_RECORD_START device=%s session=%s initiator=%s invited=%s delivered=%s",
            device_id,
            record.id,
            initiator_username,
            len(invited),
            delivered,
        )
        return {"ok": True, "session": record.public(), "invited": len(invited), "delivered": delivered,
                "resume_token": record.receive_token}

    def status(self, device_id: str) -> dict[str, Any]:
        now = time.time()
        with self._lock:
            self._purge_locked(now)
            active = self._find_for_device_locked(device_id, now)
            if active is not None:
                return {"ok": True, "active": True, "session": active.public()}
            recent = [
                item
                for item in self._sessions.values()
                if item.device_id == device_id and item.stopped
            ]
            if recent:
                latest = max(recent, key=lambda item: item.stopped_at)
                return {"ok": True, "active": False, "session": latest.public()}
        return {"ok": True, "active": False, "session": None}

    def respond(
        self, session_id: str, client_id: str, username: str, accept: bool, *, device_id: str, actor_session: str,
    ) -> dict[str, Any]:
        now = time.time()
        with self._lock:
            self._purge_locked(now)
            record = self._sessions.get(str(session_id))
            if record is None:
                return {"ok": False, "error": "record_session_missing"}
            # Bind the URL-authorized device to the selected record before
            # changing participant state or relaying any diagnostic data.
            if record.device_id != device_id:
                return {"ok": False, "error": "record_not_invited"}
            participant = record.participants.get(str(client_id))
            clients = self._clients_locked(device_id)
            client = clients.get(str(client_id))
            scope = self._login_scope(client, actor_session)
            if participant is None or participant.username != username or not scope:
                return {"ok": False, "error": "record_not_invited"}
            if record.stopped:
                return {"ok": False, "error": "record_already_stopped"}
            removed = []
            if accept and participant.state in (STATE_DECLINED, STATE_LEFT):
                has_room, removed = self._room_for_invite_locked(record, clients)
                if not has_room:
                    if removed:
                        self._update_initiator_roster_locked(record, clients, None, removed)
                    return {"ok": False, "error": "record_participants_full"}
            leaving = record.selective and participant.state in (STATE_ACCEPTED, STATE_LEFT)
            participant.state = STATE_ACCEPTED if accept else (STATE_LEFT if leaving else STATE_DECLINED)
            participant.resume_token = (participant.resume_token or secrets.token_urlsafe(32)) if accept else ""
            participant.login_scope = scope if accept else b""
            if not accept:
                participant.resume_waiter = None
                client.declined_record_session = record.id
            elif getattr(client, "declined_record_session", "") == record.id:
                client.declined_record_session = ""
            resume_token = participant.resume_token
            participant.responded_at = now
            state = participant.public()
            roster = record.public() if accept else None
            if not accept:
                removed = self._trim_declines_locked(record)
            self._update_initiator_roster_locked(
                record, clients, state if participant.client_id not in removed else None, removed,
            )
        log.info(
            "MIRROR_RECORD_RESPOND session=%s user=%s accept=%s",
            record.id,
            username,
            accept,
        )
        return {"ok": True, "participant": state, "selective": record.selective,
                **({"session": roster, "resume_token": resume_token} if resume_token else {})}

    def stop(self, session_id: str, username: str, *, device_id: str, actor_session: str) -> dict[str, Any]:
        now = time.time()
        with self._lock:
            self._purge_locked(now)
            record = self._sessions.get(str(session_id))
            if record is None:
                return {"ok": False, "error": "record_session_missing"}
            if (record.device_id != device_id or record.initiator_username != username
                    or record.initiator_scope != self._actor_scope(actor_session)):
                return {"ok": False, "error": "record_not_initiator"}
            if record.stopped:
                return {"ok": True, "session": record.public(), "upload_requests": 0,
                        "expires_in_ms": self._expires_in_ms(record, now)}
            record.stopped = True
            record.stopped_at = now
            record.upload_deadline = now + RECORD_UPLOAD_GRACE_SECONDS
            record.expires_at = record.upload_deadline + RECORD_DELIVERY_GRACE_SECONDS
            clients = self._clients_locked(record.device_id)
            removed = [cid for cid, p in record.participants.items() if self._abandoned_invite(p, clients)]
            for client_id in removed:
                del record.participants[client_id]
            if removed:
                self._update_initiator_roster_locked(record, clients, None, removed)
            participants = list(record.participants.values())
            upload_targets = [
                (participant, clients.get(participant.client_id))
                for participant in participants
                if participant.state == STATE_ACCEPTED and participant.uploaded_at <= 0
            ]
            others = [
                client
                for participant, client in (
                    (item, clients.get(item.client_id))
                    for item in participants
                    if item.state != STATE_ACCEPTED
                )
                if client is not None
            ]
            state = record.public()
        upload_notice = {
            "type": "record_upload_request",
            "session": record.id,
            "deadline": int(record.upload_deadline),
            "grace_seconds": int(RECORD_UPLOAD_GRACE_SECONDS),
        }
        requested = 0
        for _participant, client in upload_targets:
            if client is not None and self._push_notice(client, upload_notice):
                requested += 1
        stopped_notice = {"type": "record_stopped", "session": record.id, "reason": "initiator_stopped"}
        for client in others:
            self._push_notice(client, stopped_notice)
        log.info(
            "MIRROR_RECORD_STOP session=%s by=%s upload_requests=%s",
            record.id,
            username,
            requested,
        )
        return {"ok": True, "session": state, "upload_requests": requested,
                "expires_in_ms": self._expires_in_ms(record, now)}

    def upload(
        self, session_id: str, client_id: str, username: str, timeline: Any, *, device_id: str, actor_session: str,
    ) -> dict[str, Any]:
        snapshot, error = validate_timeline(timeline)
        if snapshot is None:
            return {"ok": False, "error": error}
        size = len(snapshot)
        if size > RECORD_UPLOAD_MAX_BYTES:
            return {"ok": False, "error": "record_payload_too_large", "bytes": size, "limit": RECORD_UPLOAD_MAX_BYTES}
        digest = hashlib.sha256(snapshot).digest()
        with self._lock:
            now = time.time()
            self._purge_locked(now)
            record = self._sessions.get(str(session_id))
            if record is None:
                return {"ok": False, "error": "record_session_missing"}
            if record.device_id != device_id:
                return {"ok": False, "error": "record_not_invited"}
            participant = record.participants.get(str(client_id))
            scope = self._login_scope(self._clients_locked(device_id).get(str(client_id)), actor_session)
            if participant is None or participant.username != username or not scope:
                return {"ok": False, "error": "record_not_invited"}
            if participant.state not in (STATE_ACCEPTED, STATE_UPLOADED):
                return {"ok": False, "error": "record_not_accepted"}
            if participant.login_scope != scope:
                return {"ok": False, "error": "record_not_invited"}
            if participant.upload is not None:
                if participant.upload.digest != digest:
                    return {"ok": False, "error": "record_already_uploaded"}
                return participant.upload.result()
            if not record.stopped or now >= record.upload_deadline:
                return {"ok": False, "error": "record_window_closed"}
            if (record.pending_bytes + size > RECORD_PENDING_SESSION_MAX_BYTES
                    or self._pending_bytes + size > RECORD_PENDING_MAX_BYTES):
                return {"ok": False, "error": "record_delivery_busy"}
            upload = RecordUpload(secrets.token_urlsafe(24), digest, snapshot, size, len(timeline["entries"]), now)
            participant.upload = upload
            record.pending_bytes += size
            self._pending_bytes += size
            result = upload.result()
        log.info("MIRROR_RECORD_UPLOAD_PENDING session=%s bytes=%s", record.id, size)
        return result

    def receive(
        self, session_id: str, client_id: str, username: str, resume_token: str, ack: str = "", *,
        device_id: str, actor_session: str,
    ) -> dict[str, Any]:
        """Offer one retained snapshot to the current initiator, or acknowledge an earlier offer."""
        with self._lock:
            now = time.time()
            self._purge_locked(now)
            record = self._sessions.get(session_id)
            if record is None:
                return {"ok": False, "error": "record_session_missing"}
            target = self._clients_locked(device_id).get(client_id)
            if (record.device_id != device_id or record.initiator_client_id != client_id
                    or not self._owner_matches(record, target, username, actor_session, resume_token)):
                return {"ok": False, "error": "record_not_initiator"}
            if not record.stopped:
                return {"ok": False, "error": "record_window_closed"}
            acknowledged_client = ""
            if ack:
                matched = next((p for p in record.participants.values() if p.upload and p.upload.id == ack), None)
                if matched is None or matched.upload is None:
                    return {"ok": False, "error": "record_invalid_ack"}
                if matched.upload.snapshot is not None:
                    if matched.upload.offered_to != client_id:
                        return {"ok": False, "error": "record_invalid_ack"}
                    # Only a receipt for previously offered bytes advances participant state.
                    # The retired consent credential can subsequently prove receipt status,
                    # but cannot restore the participant seat or read admin diagnostics.
                    matched.upload.snapshot = None
                    matched.upload.confirmation_proof = self._actor_scope(matched.resume_token)
                    matched.resume_token = ""
                    matched.uploaded_at = now
                    matched.state = STATE_UPLOADED
                    record.pending_bytes -= matched.upload.size
                    self._pending_bytes -= matched.upload.size
                    acknowledged_client = matched.client_id
            bundle = None
            snapshot = None
            for participant in record.participants.values():
                upload = participant.upload
                if upload is None or upload.snapshot is None:
                    continue
                upload.offered_to = client_id
                snapshot = upload.snapshot
                bundle = {
                    "session": record.id,
                    "upload_id": upload.id,
                    "from": {"client_id": participant.client_id, "username": participant.username},
                    "received_at": int(upload.received_at),
                    "bytes": upload.size,
                    "participant": participant.public(),
                }
                break
            result = {
                "ok": True,
                "session": record.public(),
                "acknowledged": ack,
                "_acknowledged_client": acknowledged_client,
                "bundle": bundle,
                "expires_in_ms": self._expires_in_ms(record, now),
                "in_progress": bundle is not None or (
                    now < record.upload_deadline
                    and any(p.state == STATE_ACCEPTED for p in record.participants.values())
                ),
            }
        if bundle is not None:
            bundle["timeline"] = json.loads(snapshot)
        return result

    def notify_uploaded(self, device_id: str, client_id: str, session_id: str) -> None:
        """Best-effort status notice, called on the video queue's event loop."""
        client = self._clients_locked(device_id).get(client_id)
        if client is not None and not client.queue.full():
            self._push_notice(client, {"type": "record_upload_confirmed", "session": session_id})

    def attach_client(
        self,
        device_id: str,
        client_id: str,
        username: str,
        claim_session: str = "",
        claim_role: str = "",
        resume_token: str = "",
        *,
        actor_session: str = "",
    ) -> dict[str, Any]:
        """观看端（重新）接入时对齐记录会话。

        邀请只在 `start()` 那一刻发给「当时在线」的观看端，于是有两类端会漏掉：
          - 之后才打开页面/重连的观看端（例如同一账号的手机端晚一步进入工作台）；
          - 发起端自己刷新页面后 client_id 变了，旧会话的 initiator_client_id 成了陈旧值。
        视频通道建立后调用一次这里，把两种情况补齐：
          - 原登录、同浏览器、持有专用凭据的发起端可以恢复自己的活跃或已停止会话；
          - 已明确同意的参与端可凭专用凭据恢复原席位；不得用用户名或公开浏览器标识替代凭据；
          - 其他新接入的观看端只补邀请，不继承同意状态。
        无进行中会话时是纯读操作，直接返回。
        """
        normalized = str(client_id or "").strip()
        if not normalized:
            return {"ok": False, "error": "record_client_required"}
        target: Any = None
        payload: dict[str, Any] | None = None
        role = "none"
        with self._lock:
            now = time.time()
            self._purge_locked(now)
            clients = self._clients_locked(device_id)
            target = clients.get(normalized)
            # 只认「当前确实连着这台设备、且属于调用者本人」的观看端：否则任何人都能
            # 拿别人的 client_id 来抢发起端身份或伪造参与。
            if target is None or str(getattr(target, "username", "")) != username:
                return {"ok": False, "error": "record_client_required"}
            # 宫格观看端不参与记录：不邀请、也不加参与位。
            if getattr(target, "grid_view", False):
                return {"ok": True, "role": "none", "delivered": False}
            owner_record = self._sessions.get(claim_session) if claim_role == "initiator" else None
            if owner_record is not None and owner_record.device_id == device_id and self._owner_matches(
                owner_record, target, username, actor_session, resume_token,
            ):
                if owner_record.initiator_client_id != normalized:
                    old = clients.get(owner_record.initiator_client_id)
                    waiter = self._preferred_resume_waiter(
                        clients, owner_record.initiator_resume_waiter, target, owner_record.initiator_scope,
                    )
                    old_live = old is not None and not getattr(old, "terminated", False)
                    if old_live or waiter.client_id != normalized:
                        if not old_live or target.watch_since >= old.watch_since:
                            owner_record.initiator_resume_waiter = waiter
                        return {"ok": True, "role": "resume_pending", "delivered": False, "stopped": owner_record.stopped,
                                "expires_in_ms": self._expires_in_ms(owner_record, now)}
                    owner_record.initiator_resume_waiter = None
                    owner_record.initiator_client_id = normalized
                if owner_record.stopped:
                    return {"ok": True, "role": "initiator", "session": owner_record.public(),
                            "expires_in_ms": self._expires_in_ms(owner_record, now), "delivered": False}
                state = owner_record.public()
                delivered = self._queue_initiator_notice_locked(owner_record, clients, {
                    "type": "record_session", "session": state, "role": "initiator", "client_id": normalized,
                })
                return {"ok": True, "role": "initiator", "session": state, "delivered": delivered}
            if claim_role == "initiator":
                return {"ok": True, "role": "none", "delivered": False}
            record = self._find_for_device_locked(device_id, now)
            resumed = None
            claimed_record = self._sessions.get(claim_session) if claim_role == "participant" else None
            scope = self._login_scope(target, actor_session) if claimed_record else b""
            if (scope and claimed_record and claimed_record.device_id == device_id
                    and len(resume_token) == 43 and resume_token.isascii()):
                browser_id = str(getattr(target, "browser_id", "") or "")[:64]
                confirmation_proof = self._actor_scope(resume_token)
                for candidate in claimed_record.participants.values():
                    if candidate.username != username or candidate.browser_id != browser_id or candidate.login_scope != scope:
                        continue
                    if (candidate.state == STATE_UPLOADED and candidate.upload is not None
                            and secrets.compare_digest(candidate.upload.confirmation_proof, confirmation_proof)):
                        return {"ok": True, "role": "upload_confirmed", "delivered": True}
                    if (candidate.state == STATE_ACCEPTED and candidate.resume_token
                            and now < self._participant_resume_deadline(claimed_record, candidate)
                            and secrets.compare_digest(candidate.resume_token, resume_token)):
                        resumed = candidate
                        break
                if resumed is not None and resumed.client_id != normalized:
                    current = clients.get(resumed.client_id)
                    waiter = self._preferred_resume_waiter(clients, resumed.resume_waiter, target, scope)
                    old_live = current is not None and not getattr(current, "terminated", False)
                    if old_live or waiter.client_id != normalized:
                        if not old_live or target.watch_since >= current.watch_since:
                            resumed.resume_waiter = waiter
                        remaining = self._participant_resume_deadline(claimed_record, resumed) - now
                        return {"ok": True, "role": "resume_pending", "delivered": False, "stopped": claimed_record.stopped,
                                "expires_in_ms": max(0, int(1000 * remaining))}
                    replacement = claimed_record.participants.get(normalized)
                    if ((replacement is not None and replacement.responded_at)
                            or getattr(target, "declined_record_session", "") == claimed_record.id):
                        resumed = None
                    else:
                        previous_id = resumed.client_id
                        resumed.participant_id = resumed.participant_id or previous_id
                        del claimed_record.participants[previous_id]
                        resumed.client_id = normalized
                        resumed.away = False
                        claimed_record.participants[normalized] = resumed
                        resumed.resume_waiter = None
                        # Remove both the old accepted id and any temporary
                        # invitation at the new id before inserting the real seat.
                        self._update_initiator_roster_locked(claimed_record, clients, resumed.public(),
                                                             [previous_id, normalized])
            if resumed is not None and claimed_record.stopped:
                if resumed.upload is not None:
                    return {"ok": True, "role": "upload_pending", "delivered": False}
                role = "upload"
                payload = {
                    "type": "record_upload_request",
                    "session": claimed_record.id,
                    "deadline": int(claimed_record.upload_deadline),
                    "grace_seconds": int(RECORD_UPLOAD_GRACE_SECONDS),
                    "client_id": normalized,
                }
            elif record is not None:
                participant = record.participants.get(normalized)
                terminal = self.terminal_key(target)
                if (participant is None and (not record.selective or username in record.pending_users
                                              or terminal in record.pending_terminals)
                        and getattr(target, "declined_record_session", "") != record.id):
                    record.pending_users.discard(username)
                    record.pending_terminals.discard(terminal)
                    has_room, removed = self._room_for_invite_locked(record, clients)
                    if has_room:
                        participant = RecordParticipant(
                            client_id=normalized,
                            username=username,
                            browser_id=self._browser_id(target),
                        )
                        record.participants[normalized] = participant
                    else:
                        role = "rejected"
                    if participant is not None or removed:
                        self._update_initiator_roster_locked(
                            record, clients, participant.public() if participant is not None else None, removed,
                        )
                if participant is not None:
                    # 重新接入 = 结束暂离（关闭过投屏/切走过页面都算）。
                    participant.away = False
                    if participant.state in (STATE_DECLINED, STATE_LEFT):
                        return {"ok": True, "role": "none", "delivered": False}
                    if participant.responded_at <= 0:
                        role = "invited"
                        payload = {
                            "type": "record_invite",
                            "session": record.id,
                            "initiator": record.initiator_username,
                            "expires_at": int(record.expires_at),
                            "selective": record.selective,
                            "ttl_seconds": max(0, int(record.expires_at - now)),
                            "client_id": normalized,
                        }
                    else:
                        role = "participant"
                        payload = {
                            "type": "record_session",
                            "session": record.public(),
                            "role": "participant",
                            "client_id": normalized,
                        }
            else:
                recent = self._recent_stopped_locked(device_id, now)
                if recent is not None:
                    participant = recent.participants.get(normalized)
                    if (
                        participant is not None
                        and participant.state == STATE_ACCEPTED
                        and participant.upload is None
                    ):
                        role = "upload"
                        payload = {
                            "type": "record_upload_request",
                            "session": recent.id,
                            "deadline": int(recent.upload_deadline),
                            "grace_seconds": int(RECORD_UPLOAD_GRACE_SECONDS),
                            "client_id": normalized,
                        }
        delivered = False
        if target is not None and payload is not None:
            delivered = self._push_notice(target, payload)
        if role != "none":
            log.info(
                "MIRROR_RECORD_ATTACH device=%s client=%s user=%s role=%s delivered=%s",
                device_id,
                normalized,
                username,
                role,
                delivered,
            )
        result = {"ok": True, "role": role, "delivered": delivered}
        # A private HTTP response is also reliable on a static screen or when
        # video notices cannot be queued; do not rely on a duplicate notice.
        if resumed is not None and payload is not None:
            if role == "upload":
                result["upload_request"] = payload
            elif role == "participant":
                result["session"] = payload["session"]
        return result

    def note_client_left(self, device_id: str, client_id: str) -> None:
        """观看端断开：标记为「暂离」，**不退出记录**。

        用户要求：关闭投屏 / 停流不等于退出这次记录（他要反复开关投屏来复现问题）。
        所以这里只把状态标成 away 并通知发起端，参与位与已上传状态都保留；
        重新接入（attach_client）时自动恢复。真正的「退出参与」只有显式 respond(false)。
        """
        now = time.time()
        notices = []
        with self._lock:
            self._purge_locked(now)
            clients = self._clients_locked(device_id)
            old = clients.get(client_id)
            if old is not None and not getattr(old, "terminated", False):
                return
            for record in self._sessions.values():
                if record.device_id != device_id:
                    continue
                waiter = record.initiator_resume_waiter
                if waiter is not None:
                    if waiter.client_id == client_id:
                        record.initiator_resume_waiter = None
                    elif record.initiator_client_id == client_id and not waiter.notified:
                        target = self._live_resume_waiter(
                            clients, waiter.client_id, record.initiator_username,
                            record.initiator_browser_id, record.initiator_scope,
                        )
                        if target is not None:
                            waiter.notified = True
                            notices.append((target, record.id, "initiator"))
                        else:
                            record.initiator_resume_waiter = None
                for participant in record.participants.values():
                    waiter = participant.resume_waiter
                    if waiter is not None and waiter.client_id == client_id:
                        participant.resume_waiter = None
                participant = record.participants.get(client_id)
                if participant is None:
                    continue
                if not record.stopped and self._abandoned_invite(participant, clients):
                    del record.participants[client_id]
                    self._update_initiator_roster_locked(record, clients, None, [client_id])
                    continue
                waiter = participant.resume_waiter
                if waiter is not None and not waiter.notified:
                    target = None
                    if now < self._participant_resume_deadline(record, participant):
                        target = self._live_resume_waiter(
                            clients, waiter.client_id, participant.username, participant.browser_id, participant.login_scope,
                        )
                    if target is not None:
                        waiter.notified = True
                        notices.append((target, record.id, "participant"))
                    else:
                        participant.resume_waiter = None
                if not record.stopped and participant.uploaded_at <= 0:
                    participant.away = True
                    self._update_initiator_roster_locked(record, clients, participant.public(), [])
        # A wake-up is just a hint: the current authorized HTTP attach still
        # checks the claimant's token and whether the old seat really retired.
        for target, session_id, role in notices:
            if not target.queue.full():
                self._push_notice(target, {"type": "record_resume_ready", "session": session_id,
                                           "role": role, "client_id": target.id})

    def cancel_for_device(self, device_id: str, reason: str = "stream_stopped") -> None:
        """设备停流：**不结束记录**，只把参与端标成暂离并通知。

        用户要求：停止投屏/关掉投屏不应终止记录（他要反复开关投屏复现问题）。
        会话由发起端显式停止（`stop`）或 TTL 到期回收；这里只广播「暂时没画面了」。
        """
        now = time.time()
        with self._lock:
            self._purge_locked(now)
            record = self._find_for_device_locked(device_id, now)
            if record is None:
                return
            device_session = self._device_session(device_id)
            clients = getattr(device_session, "clients", None) if device_session else None
            clients = clients if isinstance(clients, dict) else {}
            for participant in record.participants.values():
                if participant.uploaded_at > 0:
                    continue
                if participant.state == STATE_ACCEPTED:
                    participant.away = True
            targets = [clients.get(item.client_id) for item in record.participants.values()]
            # The paused roster snapshot must follow previously queued updates.
            self._queue_initiator_notice_locked(record, clients, {
                "type": "record_session", "session": record.public(), "role": "initiator",
            })
        notice = {"type": "record_stream_stopped", "session": record.id, "reason": reason}
        for client in targets:
            if client is not None:
                self._push_notice(client, notice)
        log.info("MIRROR_RECORD_STREAM_STOPPED device=%s session=%s reason=%s", device_id, record.id, reason)

    def reset(self) -> None:
        """仅供测试/排查：清空所有内存态记录会话。"""
        with self._lock:
            self._sessions.clear()
            self._pending_bytes = 0


record_registry = MirrorRecordRegistry()
