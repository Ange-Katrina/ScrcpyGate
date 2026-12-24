"""多观看端「投屏记录」的 HTTP 接口。

分工：
  - start / stop：管理员，要求 CSRF 并记录操作审计；
  - status：管理员只读查询；
  - respond（是否参与）/ upload（上传自己那份完整记录）：任意有该设备观看权限的登录用户
    （被邀请者通常是普通用户），同样要求 CSRF。
多端诊断摘要限期保存在服务端；/upload 短时暂存记录，由原发起端通过 /receive 拉取并确认。
"""

from __future__ import annotations

import asyncio
import re

from fastapi import APIRouter, HTTPException, Request, Response

from .. import i18n, record_history, security, storage
from ..http_helpers import parse_body, parse_bool
from ..mirror_record import RECORD_MAX_PARTICIPANTS, record_registry
from ..services.audit_service import audit_request
from ..services.mirror_service import resolve_device_or_404

router = APIRouter()

_ERROR_STATUS = {
    "record_invalid_payload": 400,
    "record_client_required": 400,
    "record_no_viewers": 409,
    "record_session_exists": 409,
    "record_already_stopped": 409,
    "record_participants_full": 409,
    "record_already_uploaded": 409,
    "record_invalid_ack": 409,
    "record_delivery_busy": 503,
    "record_window_closed": 409,
    "record_session_missing": 404,
    "record_not_invited": 403,
    "record_not_accepted": 403,
    "record_not_initiator": 403,
    "record_payload_too_large": 413,
    "record_too_many_entries": 413,
}


def _error_message(code: str) -> str:
    translated = i18n.translate(f"server.error.{code}")
    return translated if translated and translated != f"server.error.{code}" else code


def _raise_for_error(code: str) -> None:
    raise HTTPException(status_code=_ERROR_STATUS.get(code, 400), detail=_error_message(code))


async def _viewer_or_403(request: Request, device_id: str) -> tuple[dict, str]:
    user = security.require_active_user(request)
    real_device_id = await asyncio.to_thread(resolve_device_or_404, device_id)
    allowed = await asyncio.to_thread(storage.user_can, user["username"], real_device_id, "view")
    if not allowed:
        audit_request(
            request,
            user,
            "mirror_record",
            outcome="denied",
            reason="device_permission_denied",
            severity="warning",
            target_type="device",
            target_id=real_device_id,
        )
        raise HTTPException(status_code=403, detail=i18n.translate("server.error.device_denied"))
    return user, real_device_id


def _terminal_info(cid, client):
    ua = client.websocket.headers.get("user-agent", "")
    kind = "tablet" if re.search("iPad|Tablet", ua, re.I) or ("Android" in ua and "Mobile" not in ua) else (
        "phone" if re.search("Mobile|iPhone|Android", ua, re.I) else "desktop" if ua else "unknown"
    )
    return {"id": cid, "username": client.username, "kind": kind, "ip": security.client_ip(client.websocket)}


def _idle_terminals(events, viewers, allowed, request):
    # One invitation per login, even if multiple tabs opened the events socket.
    seen = {record_registry.terminal_key(c) for c in viewers}
    own = record_registry._actor_scope(request.cookies.get(security.session_cookie_name(), ""))
    idle = {}
    for cid, client in events.items():
        if not client.ready or client.username not in allowed:
            continue
        key = record_registry.terminal_key(client)
        if key[1] and key[1] != own and key not in seen:
            idle[cid] = client
            seen.add(key)
    return idle


async def _online(device):
    from ..mirror_manager import event_users_with_view_access, manager

    names = {c.username for c in manager.events.values() if c.ready}
    return await asyncio.to_thread(event_users_with_view_access, names, device)


@router.get("/api/devices/{device_id}/mirror/record/online")
async def api_record_online(device_id: str, request: Request, response: Response):
    response.headers["Cache-Control"] = "no-store"
    security.require_admin(request)
    device = await asyncio.to_thread(resolve_device_or_404, device_id)
    from ..mirror_manager import manager

    accounts = await _online(device)
    viewers = record_registry.online(device)
    idle = _idle_terminals(manager.events, viewers, accounts, request)
    pending = record_registry.pending_terminals(device)
    return {"viewers": [_terminal_info(c.id, c) for c in viewers],
            "terminals": [dict(_terminal_info(cid, c), pending=record_registry.terminal_key(c) in pending)
                          for cid, c in idle.items()],
            "accounts": sorted(accounts - {c.username for c in viewers}), "limit": RECORD_MAX_PARTICIPANTS}


@router.post("/api/devices/{device_id}/mirror/record/invite")
async def api_record_invite(device_id: str, request: Request):
    from ..mirror_manager import manager

    security.verify_csrf(request)
    admin = security.require_admin(request)
    device = await asyncio.to_thread(resolve_device_or_404, device_id)
    body = await parse_body(request)
    ids, users = body.get("targets", []), body.get("accounts", [])
    terminals = body.get("terminals", [])
    if (not isinstance(ids, list) or not isinstance(users, list) or not isinstance(terminals, list)
            or (users and terminals) or not 0 < len(ids)+len(users)+len(terminals) <= RECORD_MAX_PARTICIPANTS
            or not all(isinstance(i, str) and 0 < len(i) <= 128 for i in ids + users + terminals)):
        _raise_for_error("record_invalid_payload")
    public_id = await asyncio.to_thread(storage.public_device_id, device)
    allowed = await _online(device) if users or terminals else set()
    idle = _idle_terminals(manager.events, record_registry.online(device), allowed, request) if terminals else {}
    chosen = {record_registry.terminal_key(idle[cid]): idle[cid] for cid in terminals if cid in idle}
    result = record_registry.invite(device, str(body.get("session")), str(body.get("client_id")), admin["username"],
                                    request.cookies.get(security.session_cookie_name(), ""), ids,
                                    [u for u in users if u in allowed], chosen)
    if result.get("error"):
        _raise_for_error(result["error"])
    pending = result.pop("pending")
    reserved = result.pop("reserved")

    async def notify(client, key):
        async with client.send_lock:
            await client.websocket.send_json({"type": "record_request", "device_id": public_id,
                                              "initiator": admin["username"], "expires_at": result["session"]["expires_at"]})
            return key

    deliveries = [(c, c.username) for c in manager.events.values() if c.username in pending and c.ready]
    deliveries.extend((chosen[key], key) for key in reserved)
    sent = await asyncio.gather(*(asyncio.wait_for(notify(c, key), 1) for c, key in deliveries), return_exceptions=True)
    notified = {key for key in sent if isinstance(key, (str, tuple))}
    record_registry.release_pending(result["session"]["session"], set(pending) - notified, set(reserved) - notified)
    result["notified"] = len(notified)
    audit_request(request, admin, "mirror_record_invite", target_type="device", target_id=device,
                  metadata={"delivered": result["delivered"], "notified": result["notified"]})
    return result


@router.post("/api/devices/{device_id}/mirror/record/checkpoint")
async def api_record_checkpoint(device_id: str, request: Request):
    security.verify_csrf(request)
    user, device = await _viewer_or_403(request, device_id)
    body = await parse_body(request)
    stream = body.get("stream")
    status = body.get("status", "recording")
    if not isinstance(stream, str) or not re.fullmatch("[a-zA-Z0-9_-]{1,64}", stream) or status not in (
            "recording", "paused", "finished"):
        _raise_for_error("record_invalid_payload")
    meta = record_registry.checkpoint(device, str(body.get("session")), str(body.get("client_id")), user["username"],
                                      request.cookies.get(security.session_cookie_name(), ""))
    if not meta:
        _raise_for_error("record_not_accepted")
    try:
        rows = record_history.project(body.get("entries"))
        return await asyncio.to_thread(record_history.append, meta, security.client_ip(request), stream, rows, status)
    except ValueError:
        _raise_for_error("record_invalid_payload")


@router.get("/api/devices/{device_id}/mirror/record/history")
async def api_record_history(device_id: str, request: Request, response: Response, session: str = "", offset: int = 0):
    response.headers["Cache-Control"] = "no-store"
    security.require_admin(request)
    device = await asyncio.to_thread(resolve_device_or_404, device_id)
    return await asyncio.to_thread(record_history.history, device, session, max(0, offset))


@router.get("/api/devices/{device_id}/mirror/record/history/export")
async def api_record_history_export(device_id: str, request: Request, session: str):
    security.require_admin(request)
    device = await asyncio.to_thread(resolve_device_or_404, device_id)
    payload = await asyncio.to_thread(record_history.export_json, device, session)
    if payload is None:
        _raise_for_error("record_session_missing")
    return Response(content=payload, media_type="application/json", headers={"Cache-Control": "no-store"})


@router.post("/api/devices/{device_id}/mirror/record/delete")
async def api_record_delete(device_id: str, request: Request):
    security.verify_csrf(request)
    admin = security.require_admin(request)
    device = await asyncio.to_thread(resolve_device_or_404, device_id)
    sid = str((await parse_body(request)).get("session", ""))
    if not await asyncio.to_thread(record_history.delete, device, sid):
        _raise_for_error("record_window_closed")
    audit_request(request, admin, "mirror_record_delete", target_type="device", target_id=device)
    return {"ok": True}


@router.post("/api/devices/{device_id}/mirror/record/start")
async def api_mirror_record_start(device_id: str, request: Request, response: Response):
    response.headers["Cache-Control"] = "no-store"
    security.verify_csrf(request)
    admin = security.require_admin(request)
    real_device_id = await asyncio.to_thread(resolve_device_or_404, device_id)
    payload = await parse_body(request)
    client_id = str((payload or {}).get("client_id") or "").strip()
    result = await asyncio.to_thread(
        record_registry.start, real_device_id, client_id, str(admin.get("username") or ""),
        selective=payload.get("selective") is True,
        actor_session=request.cookies.get(security.session_cookie_name(), ""),
    )
    audit_request(
        request,
        admin,
        "mirror_record_start",
        outcome="success" if result.get("ok") else "denied",
        reason=str(result.get("error") or ""),
        severity="info" if result.get("ok") else "warning",
        target_type="device",
        target_id=real_device_id,
        metadata={"invited": result.get("invited", 0), "delivered": result.get("delivered", 0)},
    )
    if not result.get("ok"):
        _raise_for_error(str(result.get("error") or "record_invalid_payload"))
    return result


@router.post("/api/devices/{device_id}/mirror/record/stop")
async def api_mirror_record_stop(device_id: str, request: Request):
    security.verify_csrf(request)
    admin = security.require_admin(request)
    real_device_id = await asyncio.to_thread(resolve_device_or_404, device_id)
    payload = await parse_body(request)
    session_id = str((payload or {}).get("session") or "").strip()
    result = await asyncio.to_thread(
        record_registry.stop, session_id, str(admin.get("username") or ""), device_id=real_device_id,
        actor_session=request.cookies.get(security.session_cookie_name(), ""),
    )
    audit_request(
        request,
        admin,
        "mirror_record_stop",
        outcome="success" if result.get("ok") else "denied",
        reason=str(result.get("error") or ""),
        severity="info" if result.get("ok") else "warning",
        target_type="device",
        target_id=real_device_id,
        metadata={"upload_requests": result.get("upload_requests", 0)},
    )
    if not result.get("ok"):
        _raise_for_error(str(result.get("error") or "record_session_missing"))
    record_registry.notify_resume_waiters_stopped(real_device_id, session_id)
    if result.get("session", {}).get("selective"):
        await asyncio.to_thread(record_history.finish, session_id)
    return result


@router.get("/api/devices/{device_id}/mirror/record/status")
async def api_mirror_record_status(device_id: str, request: Request):
    security.require_admin(request)
    real_device_id = await asyncio.to_thread(resolve_device_or_404, device_id)
    return await asyncio.to_thread(record_registry.status, real_device_id)


@router.post("/api/devices/{device_id}/mirror/record/attach")
async def api_mirror_record_attach(device_id: str, request: Request, response: Response):
    """观看端接入视频通道后对齐记录会话（补邀请 / 补上传请求 / 发起端重连拿回主导权）。

    服务端据此把「邀请」从「start 那一刻在线」扩展到「整段记录期间任何新接入的观看端」，
    解决同一账号的其它设备（手机端）晚一步进入工作台时收不到邀请的问题。
    """
    response.headers["Cache-Control"] = "no-store"
    security.verify_csrf(request)
    user, real_device_id = await _viewer_or_403(request, device_id)
    payload = await parse_body(request)
    body = payload or {}
    result = await asyncio.to_thread(
        record_registry.attach_client,
        real_device_id,
        str(body.get("client_id") or "").strip(),
        str(user.get("username") or ""),
        str(body.get("session") or "").strip(),
        str(body.get("role") or "").strip(),
        str(body.get("resume_token") or "").strip(),
        actor_session=request.cookies.get(security.session_cookie_name(), ""),
    )
    if not result.get("ok"):
        _raise_for_error(str(result.get("error") or "record_client_required"))
    return result


@router.post("/api/devices/{device_id}/mirror/record/respond")
async def api_mirror_record_respond(device_id: str, request: Request, response: Response):
    """被邀请的观看端表示是否参与（参与者通常是普通用户）。"""
    response.headers["Cache-Control"] = "no-store"
    security.verify_csrf(request)
    user, real_device_id = await _viewer_or_403(request, device_id)
    payload = await parse_body(request)
    body = payload or {}
    session_id = str(body.get("session") or "").strip()
    client_id = str(body.get("client_id") or "").strip()
    accept = parse_bool(body.get("accept"))
    result = await asyncio.to_thread(
        record_registry.respond, session_id, client_id, str(user.get("username") or ""), accept,
        device_id=real_device_id,
        actor_session=request.cookies.get(security.session_cookie_name(), ""),
    )
    audit_request(
        request,
        user,
        "mirror_record_respond",
        outcome="success" if result.get("ok") else "denied",
        reason=str(result.get("error") or ""),
        severity="info" if result.get("ok") else "warning",
        target_type="device",
        target_id=real_device_id,
        metadata={"accept": accept},
    )
    if not result.get("ok"):
        _raise_for_error(str(result.get("error") or "record_session_missing"))
    if not accept and result.get("selective"):
        await asyncio.to_thread(record_history.finish, session_id, result["participant"]["participant_id"])
    return result


@router.post("/api/devices/{device_id}/mirror/record/upload")
async def api_mirror_record_upload(device_id: str, request: Request):
    """参与者上传自己的完整记录；只在发起端确认后标为送达。"""
    security.verify_csrf(request)
    user, real_device_id = await _viewer_or_403(request, device_id)
    payload = await parse_body(request)
    body = payload or {}
    session_id = str(body.get("session") or "").strip()
    client_id = str(body.get("client_id") or "").strip()
    result = await asyncio.to_thread(
        record_registry.upload,
        session_id,
        client_id,
        str(user.get("username") or ""),
        body.get("timeline"),
        device_id=real_device_id,
        actor_session=request.cookies.get(security.session_cookie_name(), ""),
    )
    audit_request(
        request,
        user,
        "mirror_record_upload",
        outcome="success" if result.get("ok") else "denied",
        reason=str(result.get("error") or ""),
        severity="info" if result.get("ok") else "warning",
        target_type="device",
        target_id=real_device_id,
        metadata={
            "entries": result.get("entries", 0),
            "bytes": result.get("bytes", 0),
            "delivered": bool(result.get("delivered")),
            "pending": bool(result.get("pending")),
        },
    )
    if not result.get("ok"):
        _raise_for_error(str(result.get("error") or "record_invalid_payload"))
    return result


@router.post("/api/devices/{device_id}/mirror/record/receive")
async def api_mirror_record_receive(device_id: str, request: Request, response: Response):
    """Return (or acknowledge) one snapshot over an authenticated, scoped HTTP request."""
    response.headers["Cache-Control"] = "no-store"
    security.verify_csrf(request)
    security.require_admin(request)
    user, real_device_id = await _viewer_or_403(request, device_id)
    body = await parse_body(request)
    session_id = str(body.get("session") or "").strip()
    result = await asyncio.to_thread(
        record_registry.receive,
        session_id,
        str(body.get("client_id") or "").strip(),
        str(user.get("username") or ""),
        str(body.get("resume_token") or "").strip(),
        str(body.get("ack") or "").strip(),
        device_id=real_device_id,
        actor_session=request.cookies.get(security.session_cookie_name(), ""),
    )
    if not result.get("ok"):
        _raise_for_error(str(result.get("error") or "record_invalid_payload"))
    acknowledged_client = result.pop("_acknowledged_client", "")
    if acknowledged_client:
        record_registry.notify_uploaded(real_device_id, acknowledged_client, session_id)
    return result
