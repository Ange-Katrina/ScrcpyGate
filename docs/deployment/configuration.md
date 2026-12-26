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

## Runtime settings in the admin console

Each page saves its own overrides. Choose **Inherit** and save to remove an override.

| Location | Settings |
| --- | --- |
| Quality & transfer → Runtime settings | WebRTC master switch, encoder, transport, ADB discovery and per-device WebRTC |
| Security → Login sessions | Session limits, persistence and active sessions |
| Site settings | Login page name, notice, version visibility and deployment diagnostics |
| Log audit → Storage and maintenance | Logging levels, file rotation and watch history retention |

## WebRTC and scrcpy

Open **Quality & transfer → Transport link → WebRTC settings**. This opens the global **Transport and connections** group in Runtime settings. Save there. The next capture uses the new settings without a service restart.

- `transport.SG_RTC_ENABLED` defaults to `true` and respects each device's opt-in and any deployment restriction in `SG_RTC_TARGET`. Turning it off sends new viewers over WebSocket and starts new captures over standard ADB. Existing peers keep playing. Turning it back on preserves the device choices.
- Standard mirroring and WebRTC both use the bundled scrcpy 5.1. WebRTC requires Raw v2. An exact `SG_RTC_TARGET` enables that device by default and restricts WebRTC to that address. With no target, enable WebRTC per device.
- Upgrades ignore the retired `SCRCPY_SERVER_VERSION` key in environment variables, YAML and stored settings. Remove it from deployment files when convenient.

## Automatic bitrate feedback

For **Auto** network mode, set **Quality & transfer → Runtime settings → Video encoder** globally or per device.
Alternatively set `encoder.SG_AUTO_RATE_POLICY` in runtime YAML or use the environment variable
`SG_AUTO_RATE_POLICY`. Device and global admin overrides take precedence over environment/YAML.
The encoder reads the setting on the **next device stream start**, not when another tab joins the existing stream.
The control lease itself is checked throughout that stream.

| Value | Which viewer’s feedback influences the same shared encoder? |
| --- | --- |
| `shared` (default) | Keep the existing logic: any viewer's sustained high RTT/WebRTC loss can lower the target. |
| `controller_first` | Use the controller’s network feedback (RTT, loss and probe timeouts) if the current device lease matches exactly one live, non-grid viewer that previously acknowledged a probe. Otherwise use the shared policy. A healthy spectator does not hide a controller’s timeout. |

Both modes count **all** viewers for the per-device budget (`SG_AUTO_UPLINK_MBPS`, default 10 Mbps, 20% headroom).
Queue overflow/drops at the gateway and measured fanout overshoot can still lower the shared target, even under
controller-first. One poor spectator can receive worse playback; this is not independent per-viewer encoding or a traffic shaper.

The workbench reports the effective video budget after the 20% reserve, the active viewer count and the estimated
capacity at the minimum shared target (normally 0.1 Mbps per viewer). For example, 0.5 Mbps configured leaves
0.4 Mbps for video: four viewers fit at the minimum; the fifth shows **Uplink budget too low**. The warning does
not block or disconnect viewers. Actual traffic can still exceed the target, and changing the budget requires a new stream.

`SG_AUTO_UPLINK_MBPS` may come from the shell or Compose `--env-file`. If omitted there, the regular service still uses
its own `.env` value. An explicitly empty value falls through to runtime YAML or the built-in default. Saved global/device
settings still take precedence; a new budget applies when that device starts its next stream.

To undo the policy on this version, set `shared` and start a new device stream. **Before reverting to V8**,
select **Inherit** for this new key in each global/device scope that saved it and save the changes.
Remove the key from runtime YAML as well. Saving an explicit `shared` is not enough on older releases
which do not recognize the key. Existing V8 settings need no migration.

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

## Stopping ALAS on account expiry

The account expiry policy defaults to off. When enabled, an expired or disabled account's running ALAS config is
stopped automatically only if no other active account is assigned and allowed to run it. A regular co-runner also
needs view access to the enabled bound device. The guard does not stop anything if it cannot check the permissions.
Access revocation, control lock cleanup and the expiry audit do not wait for the ALAS Runtime. Automatic
stops are best effort in a bounded background queue: a slow or unavailable Runtime can delay the stop,
and the worker rechecks the current account and shared permissions just before sending it. This does not
modify the permissions for manual ALAS controls.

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
