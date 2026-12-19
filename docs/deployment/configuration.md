# Configuration

ScrcpyGate configuration has three layers.

1. Compose deployment settings cover the image, host port, data directory and network mode.
2. Application environment settings cover security, ADB, mirroring, logging and ALAS limits.
3. Database settings are owned by the admin console and SQLite.

A normal installation does not need a `.env` file. Application settings use code defaults and `.env` is only for overrides.
Both Compose entrypoints load `.env` through an optional `env_file`. A missing file is allowed. This requires Docker Compose 2.24.0 or newer.

## Recommended settings

| Use case | Variable | Default | Notes |
| --- | --- | --- | --- |
| Host bind | `WEB_SCRCPY_BIND` | `127.0.0.1` | In bridge mode this controls the published host address. The container still listens on `0.0.0.0:5000`. |
| Host port | `WEB_SCRCPY_PORT` | `5000` | Published host port in bridge mode. |
| Data path | `WEB_SCRCPY_DATA_HOST` | `./data` | Host path for the Compose bind mount. |
| Public URL | `PUBLIC_BASE_URL` | empty | Complete HTTP/HTTPS URL behind the reverse proxy. |
| Image | `SCRCPYGATE_IMAGE` | `ghcr.io/ange-katrina/scrcpygate:dev` | A tag or digest may be used. |
| ADB | `ADB_AUTOCONNECT` | `true` | Allows the network ADB `adb connect` fallback. |
| ADB | `ADB_SERVER_SOCKET` | empty | Reuses a host ADB server only with host networking. |
| ADB | `ADB_PATH` | empty | Finds `adb` through `PATH` when empty. |
| Mirroring | `SCRCPY_STREAM_MODE` | `raw` | Keeps Raw v2 as the default transport. |
| ALAS recovery | `ALAS_HEALTH_CHECK_ENABLED` | `true` | Enables the daily ALAS status check and conservative recovery pass. |
| ALAS recovery | `ALAS_HEALTH_CHECK_INTERVAL_SECONDS` | `86400` | Check interval. Values are clamped to 5 minutes–7 days. |
| ALAS recovery | `ALAS_HEALTH_CHECK_STARTUP_DELAY_SECONDS` | `60` | Delay before the first pass after application startup. |
| Logging | `LOG_LEVEL` | `INFO` | Application log level. |
| Documentation | `ENABLE_API_DOCS` | `false` | Enables the API documentation endpoints. |

## Minimal reverse-proxy setup

Set the public URL and source boundary when using a reverse proxy.

```dotenv
PUBLIC_BASE_URL=https://scrcpy.example.com
ALLOWED_HOSTS=scrcpy.example.com
ALLOWED_ORIGINS=https://scrcpy.example.com
TRUST_PROXY=true
TRUSTED_PROXY_IPS=127.0.0.1,::1
SESSION_COOKIE_SECURE=true
```

Only enable `TRUST_PROXY` for trusted proxy addresses. Do not enable `ALLOW_NULL_ORIGIN` or `ALLOW_MISSING_WEBSOCKET_ORIGIN` to work around a source validation problem.

## Advanced variables

- `ADB_*` controls device probing, reconnects and the opt-in rotation fallback.
- `SCRCPY_*` controls encoder hints, Raw v2 limits, timeouts and socket keepalive.
- `VIDEO_*` and `MIRROR_*` control queues, viewer cleanup and record upload limits.
- `ALAS_*` controls ALAS proxy sizes, policy traversal budgets, outbound restrictions and the daily health check.
- `LOGIN_*`, `MIN_PASSWORD_LENGTH` and `PASSWORD_PBKDF2_ITERATIONS` control login protection and password policy.
- `LOG_*` and `AUDIT_*` control logging, queues and audit retention bounds.

All other supported overrides remain documented in `.env.example`. Values read during process or module initialization require a container restart after changes.
Database settings are not reset by environment defaults. Existing database values retain their existing precedence.

## Compose rules

Compose interpolation and the container environment are separate stages. `${VAR:-default}` is resolved while Compose parses YAML,
`env_file` passes variables into the container, and explicit service `environment` values take precedence. Host shell variables do not enter the container unless Compose declares them.

Official references:

- [Docker Compose environment variables](https://docs.docker.com/compose/how-tos/environment-variables/)
- [Docker Compose environment precedence](https://docs.docker.com/compose/how-tos/environment-variables/envvars-precedence/)
- [Compose `env_file` specification](https://docs.docker.com/reference/compose-file/container-spec/#env_file)
- [Compose interpolation](https://docs.docker.com/reference/compose-file/interpolation/)

## Automatic stream cleanup

Open **Admin → Quality & transport → Auto-stop**. Settings are stored in SQLite. No Compose changes are needed.

New installations release control after 5 minutes without a successful device command. Viewing continues. The workbench stops watching after 30 minutes without interaction or 5 minutes in a hidden tab, whichever occurs first. Focus loss is optional. Switching tabs does not restart a running focus timer. Grid view can opt out of inactivity only.

The 60-second warning is included in the timeout. Clicks, drags, scrolling and keyboard input count as activity. Heartbeats, pointer movement without dragging, automatic reconnects and incoming frames do not. Keep watching resets inactivity only. Restart stopped views manually. The server checks deadlines using the latest browser reports. Frozen tabs may miss warnings.

The last viewer leaving normally starts a 30-second cleanup timer. Network loss uses a separate 15-second grace period. Returning viewers and pending reservations protect the stream. A device-wide session limit, disabled by default, ends viewing for everyone on that device.

On upgrade, existing unattended stream delays are converted from minutes to seconds for both timers. A previous zero preserves the runtime grace setting for normal departures and initializes the network delay to 5 seconds. Both new inactivity timers start disabled on upgrades. Existing visibility and focus durations are retained and now include the warning. Reload workbench tabs after upgrading.
