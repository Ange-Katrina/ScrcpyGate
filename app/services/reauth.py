"""Rate-limited password confirmation for authenticated account changes."""
import asyncio

from fastapi import HTTPException, Request

from .. import i18n, security, storage
from .audit_service import audit_request


async def confirm_password(request: Request, user: dict, password: object) -> None:
    if not isinstance(password, str) or not password:
        raise HTTPException(400, i18n.translate("server.error.current_password_incorrect"))
    username = user["username"]
    attempt = security.reserve_login_attempt(request, username)
    if not attempt["allowed"]:
        raise HTTPException(429, i18n.translate("login.error.rate_limited"),
                            headers={"Retry-After": str(attempt["retry_after"])})
    if not await asyncio.to_thread(storage.verify_password, password, user["password_hash"]):
        security.login_failure_from_reservation(request, username, attempt)
        audit_request(request, user, "password_check_failed", outcome="denied", severity="warning",
                      reason="current_password_invalid", target_type="account", target_id=username)
        raise HTTPException(403, i18n.translate("server.error.current_password_incorrect"))
    security.refund_login_attempt(request, username, attempt)
    session = security.get_current_session(request)
    active = await asyncio.to_thread(storage.get_session, session["sid"]) if session else None
    if not active or active["username"] != username:
        raise HTTPException(401, i18n.translate("server.security.login_required"))
