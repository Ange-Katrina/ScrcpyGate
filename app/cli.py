import json
import sys

from . import storage


def _provision_alas_key() -> int:
    """Provision the server-side credential key; the key value is never printed."""
    from . import alas_secrets

    if alas_secrets.injected_key_present():
        if not alas_secrets.key_is_valid():
            print(json.dumps({"ok": False, "action": "failed", "error": "invalid_injected_key"}, sort_keys=True))
            return 1
        print(json.dumps({"ok": True, "action": "environment", "source": "environment"}, sort_keys=True))
        return 0
    try:
        summary = alas_secrets.provision_key_file()
    except alas_secrets.AlasTokenError as exc:
        print(json.dumps({"ok": False, "action": "failed", "error": str(exc)}, sort_keys=True))
        return 1
    print(json.dumps(summary, sort_keys=True))
    return 0


def main() -> int:
    command = sys.argv[1] if len(sys.argv) > 1 else ""
    if command == "generate-alas-key":
        if sys.argv[2:]:
            print("unknown option for ALAS key provisioning", file=sys.stderr)
            return 2
        return _provision_alas_key()

    if command == "reset-admin":
        if sys.argv[2:]:
            return 2
        password = sys.stdin.readline().rstrip("\r\n")
        if error := storage.validate_password(password, "admin"):
            print(error, file=sys.stderr)
            return 2
        storage.init_db()
        with storage.db_connect() as conn:
            changed = conn.execute(
                "INSERT INTO users(username,password_hash,role,created_at) "
                "SELECT 'admin',?,'admin',datetime('now') WHERE EXISTS(SELECT 1 FROM users) "
                "AND (NOT EXISTS(SELECT 1 FROM users WHERE role='admin') "
                "OR EXISTS(SELECT 1 FROM users WHERE username='admin' AND role='admin')) "
                "ON CONFLICT(username) DO UPDATE SET password_hash=excluded.password_hash,"
                "role='admin',must_change_password=0,password_reminder_pending=0", (storage.hash_password(password),)
            ).rowcount
            if not changed:
                print("administrator not found", file=sys.stderr)
                return 1
            conn.execute("DELETE FROM sessions WHERE username='admin'")
            conn.commit()
        return 0
    # 容器/服务器上没有后台可用时（例如管理员把自己封了），这三条命令是唯一的出口。
    # 它们直接改数据库：运行中的进程按内存快照判定，跨进程改动最多 5 秒（SNAPSHOT_TTL）后生效。
    if command == "ban-list":
        if sys.argv[2:]:
            print("unknown option for ban list", file=sys.stderr)
            return 2
        from . import ip_ban

        storage.init_db()
        listing = ip_ban.list_bans(include_inactive=True, limit=200)
        counters = ip_ban.counters()
        print(json.dumps(
            {
                "ok": True,
                "counters": counters,
                "bans": [
                    {
                        "ip": row["ip"],
                        "active": row["active"],
                        "permanent": row["permanent"],
                        "expires_ts": row["expires_ts"],
                        "remaining_seconds": row["remaining_seconds"],
                        "reason": row["reason"],
                        "actor": row["actor"],
                    }
                    for row in listing["items"]
                ],
            },
            ensure_ascii=False,
            sort_keys=True,
        ))
        return 0

    if command == "unban":
        target = sys.argv[2] if len(sys.argv) > 2 else ""
        if not target or len(sys.argv) > 3:
            print("usage: python -m app.cli unban <ip>", file=sys.stderr)
            return 2
        from . import ip_ban

        storage.init_db()
        try:
            row = ip_ban.unban(target, actor="cli")
        except ip_ban.BanError as exc:
            print(json.dumps({"ok": False, "error": exc.code}, sort_keys=True))
            return 1
        if row is None:
            print(json.dumps({"ok": False, "error": "not_banned", "ip": target}, sort_keys=True))
            return 1
        print(json.dumps({"ok": True, "ip": row["ip"], "active": row["active"]}, ensure_ascii=False, sort_keys=True))
        return 0

    if command == "ban":
        from . import ip_ban

        arguments = sys.argv[2:]
        if not arguments:
            print("usage: python -m app.cli ban <ip> [--preset 15m|1h|24h|7d|permanent] [--seconds N] [--reason TEXT]", file=sys.stderr)
            return 2
        target = arguments[0]
        options = {"preset": None, "seconds": None, "reason": ""}
        index = 1
        while index < len(arguments):
            flag = arguments[index]
            value = arguments[index + 1] if index + 1 < len(arguments) else ""
            if flag == "--preset":
                options["preset"] = value
            elif flag == "--seconds":
                options["seconds"] = value
            elif flag == "--reason":
                options["reason"] = value
            else:
                print(f"unknown option for ban: {flag}", file=sys.stderr)
                return 2
            index += 2
        storage.init_db()
        try:
            row = ip_ban.ban(
                target,
                seconds=options["seconds"],
                preset=options["preset"],
                reason=options["reason"],
                actor="cli",
            )
        except ip_ban.BanError as exc:
            print(json.dumps({"ok": False, "error": exc.code}, sort_keys=True))
            return 1
        print(json.dumps(
            {
                "ok": True,
                "ip": row["ip"],
                "permanent": row["permanent"],
                "expires_ts": row["expires_ts"],
                "reason": row["reason"],
            },
            ensure_ascii=False,
            sort_keys=True,
        ))
        return 0

    if command == "geo-status":
        if sys.argv[2:]:
            print("unknown option for geo status", file=sys.stderr)
            return 2
        from . import geo_access

        storage.init_db()
        print(json.dumps(geo_access.status(), ensure_ascii=False, sort_keys=True))
        return 0

    if command == "geo-off":
        if sys.argv[2:]:
            print("unknown option for geo off", file=sys.stderr)
            return 2
        from . import geo_access

        storage.init_db()
        # 误锁恢复出口：GEO 在 enforce 且缺库时会拒绝**所有**请求（含管理接口），
        # 此时只能靠这条命令（或环境变量 GEO_ENFORCE_DISABLED=true）把策略改回 off。
        # 写库后运行中的进程按策略缓存 TTL（≤5 秒）生效，不需要重启。
        before = geo_access.policy(force=True).mode
        storage.save_ui_settings({"geo_mode": "off"})
        geo_access.invalidate_policy()
        after = geo_access.policy(force=True).mode
        print(json.dumps({"ok": after == "off", "mode_before": before, "mode_after": after}, sort_keys=True))
        return 0 if after == "off" else 1

    print("unknown command", file=sys.stderr)
    return 2


if __name__ == "__main__":
    raise SystemExit(main())
