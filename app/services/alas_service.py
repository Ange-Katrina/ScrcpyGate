from fastapi import HTTPException

from .. import alas, i18n, storage
from .mirror_service import resolve_device_or_404
def _alas_binding_accessible(user: dict, binding: dict) -> bool:
    """Authorize the stored device even when the caller omits its selector."""
    if user.get("role") == "admin":
        return True
    device_id = str(binding.get("device_id") or "").strip()
    return bool(
        device_id and binding.get("username") == user["username"]
        and storage.user_can(user["username"], device_id, "view")
    )


def _admin_device_bindings(username: str, device_id: str) -> list[dict]:
    """Show each shared configuration once, preferring the administrator's own defaults."""
    rows = storage.list_user_alas_bindings(device_id=device_id)
    rows.sort(key=lambda row: row["username"] != username)
    configs = {}
    for row in rows:
        configs.setdefault(row["config_name"].lower(), row)
    return list(configs.values())


def alas_binding_for_user(
    user: dict,
    allow_admin_global: bool = False,
    config_name: str | None = None,
    device_id: str | None = None,
) -> dict | None:
    requested = str(config_name or "").strip()
    if requested:
        try:
            requested = alas.sanitize_config_name(requested)
        except ValueError:
            return None
        if user.get("role") == "admin" and device_id is not None:
            binding = storage.get_user_alas_binding(user["username"], requested, device_id) or storage.get_alas_binding_by_config(requested, device_id)
        else:
            binding = storage.get_user_alas_binding(user["username"], requested, device_id)
    else:
        if user.get("role") == "admin" and device_id is not None:
            bindings = _admin_device_bindings(user["username"], device_id)
            binding = bindings[0] if bindings else None
        else:
            binding = storage.get_user_alas_config(user["username"], device_id)
    if binding and binding.get("config_name"):
        if not _alas_binding_accessible(user, binding):
            return None
        if user.get("role") == "admin":
            binding = {**binding, "can_run": True, "can_edit": True}
        return binding
    if user.get("role") == "admin" and device_id is not None:
        # Administrators inherit ALAS access globally.  A device-scoped row is
        # optional; keep the selected device in the fallback so the embed
        # proxy never loses its context.
        return {
            "username": user["username"],
            "config_name": requested or storage.get_setting("alas_current_config", "alas"),
            "device_id": device_id,
            "device_name": "",
            "can_run": True,
            "can_edit": True,
            "is_default": not requested,
            "updated_at": 0,
            "admin_fallback": True,
        }
    if allow_admin_global and user.get("role") == "admin" and device_id is None:
        return {
            "username": user["username"],
            "config_name": requested or storage.get_setting("alas_current_config", "alas"),
            "can_run": True,
            "can_edit": True,
            "is_default": not requested,
            "updated_at": 0,
            "admin_fallback": True,
        }
    return None


def require_alas_binding(
    user: dict,
    *,
    config_name: str | None = None,
    device_id: str | None = None,
    run: bool = False,
    edit: bool = False,
) -> dict:
    requested = str(config_name or "").strip()
    if requested:
        try:
            requested = alas.sanitize_config_name(requested)
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=i18n.translate("server.error.invalid_alas_config")) from exc
    binding = alas_binding_for_user(
        user,
        allow_admin_global=user.get("role") == "admin",
        config_name=requested or None,
        device_id=device_id,
    )
    if not binding:
        raise HTTPException(status_code=403, detail=i18n.translate("server.error.alas_config_not_bound"))
    if run and not binding.get("can_run"):
        raise HTTPException(status_code=403, detail=i18n.translate("server.error.alas_run_denied"))
    if edit and not binding.get("can_edit"):
        raise HTTPException(status_code=403, detail=i18n.translate("server.error.alas_edit_denied"))
    try:
        binding["config_name"] = alas.sanitize_config_name(binding.get("config_name"))
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=i18n.translate("server.error.invalid_bound_alas_config")) from exc
    return binding


def public_user_alas_bindings(user: dict, device_id: str | None = None) -> list[dict]:
    if user.get("role") == "admin":
        bindings = (
            _admin_device_bindings(user["username"], device_id)
            if device_id is not None
            else storage.list_user_alas_bindings(user["username"])
        )
        if not bindings and device_id is None:
            bindings = [alas_binding_for_user(user, allow_admin_global=True)]
    else:
        bindings = storage.list_user_alas_bindings(user["username"], device_id, public_labels=True)
    return [
        {
            "config_name": binding["config_name"],
            "device_id": storage.public_device_id(binding.get("device_id")) if binding.get("device_id") else "",
            "device_name": str(binding.get("device_name") or ""),
            "can_run": bool(user.get("role") == "admin" or binding.get("can_run")),
            "can_edit": bool(user.get("role") == "admin" or binding.get("can_edit")),
            "is_default": bool(binding.get("is_default")),
        }
        for binding in bindings
        if binding and binding.get("config_name") and _alas_binding_accessible(user, binding)
    ]


def public_admin_alas_bindings(bindings: list[dict]) -> list[dict]:
    """Expose ALAS assignments without leaking internal device identifiers."""
    result = []
    for binding in bindings:
        item = dict(binding)
        internal_device_id = str(item.pop("device_id", "") or "").strip()
        item["device_id"] = storage.public_device_id(internal_device_id) if internal_device_id else ""
        item["device_name"] = str(item.get("device_name") or "")
        result.append(item)
    return result


def _with_effective(bindings: list[dict], active_usernames: set[str]) -> list[dict]:
    """给归属行标出「这个账号现在到底能不能用这条授权」。

    停用/已到期的账号（``user_is_active`` 为假）写了绑定也不会生效，读模型里必须
    区分开，否则管理员看到的是一条看起来正常、实际全部被 user_can / require_alas_binding
    拒绝的授权。
    """
    rows = []
    for binding in bindings:
        item = dict(binding)
        username = str(item.get("username") or "")
        item["user_active"] = bool(username and username in active_usernames)
        item["effective"] = bool(item["user_active"] and item.get("config_name"))
        rows.append(item)
    return rows


def admin_alas_permissions_payload() -> dict:
    devices = storage.list_all_devices()
    users = storage.list_users()
    active_usernames = {str(user["username"]) for user in users if storage.user_is_active(user)}
    return {
        "bindings": _with_effective(public_admin_alas_bindings(storage.list_user_alas_configs()), active_usernames),
        "assignments": _with_effective(public_admin_alas_bindings(storage.list_user_alas_bindings()), active_usernames),
        "users": users,
        "devices": [
            {
                "device_id": storage.public_device_id(device["id"]),
                "name": str(device.get("name") or ""),
                "enabled": bool(device.get("enabled")),
            }
            for device in devices
        ],
    }


def admin_overview_storage_payload() -> tuple[list[dict], list[dict], list[dict], dict]:
    alas_bindings = storage.list_user_alas_bindings()
    return (
        storage.list_all_devices(),
        storage.list_users(),
        alas_bindings,
        {"enabled": False},
    )


def alas_device_for_user(user: dict, device_ref: str | None) -> str | None:
    """Resolve an optional public device reference and enforce view access."""
    ref = str(device_ref or "").strip()
    if not ref:
        return None
    device_id = resolve_device_or_404(ref)
    if not storage.user_can(user["username"], device_id, "view"):
        raise HTTPException(status_code=403, detail=i18n.translate("server.error.device_denied"))
    return device_id
