<div align="center">

<img src="docs/assets/logo.svg" width="88" height="88" alt="ScrcpyGate logo">

# ScrcpyGate

**View and control Android devices from a browser. Share access one device at a time.**

[![Builds](https://github.com/Ange-Katrina/ScrcpyGate/actions/workflows/Builds.yml/badge.svg?branch=dev)](https://github.com/Ange-Katrina/ScrcpyGate/actions/workflows/Builds.yml?query=branch%3Adev)
[![Container](https://img.shields.io/badge/GHCR-amd64%20%7C%20arm64-2496ED.svg)](https://github.com/Ange-Katrina/ScrcpyGate/pkgs/container/scrcpygate)
[![License](https://img.shields.io/badge/license-Apache--2.0-blue.svg)](LICENSE)

English · [简体中文](README.zh.md)

[Quick start](#quick-start) · [Connect a device](#connect-a-device) · [Configuration](#configuration) · [Operations](#operations) · [Troubleshooting](#troubleshooting)

</div>

ScrcpyGate is a self-hosted gateway for [scrcpy](https://github.com/Genymobile/scrcpy).
The server connects to Android over ADB and streams H.264 video to the browser over
WebSocket. Only the server needs ADB access. Viewers can join the same stream, and
one authorized user at a time can control the device.

| What you want to do | Where to start |
| --- | --- |
| Watch one device or monitor several | Switch between single view and the grid. Expand a device card for CPU, memory and temperature when available. |
| Share a device with a team | Grant viewing and control separately, set account expiry dates and review activity in the admin console. |
| Adapt the workbench | Choose a quality preset, set fullscreen preferences and customize the toolbar by role. |
| Manage automation | Optionally connect [ALAS](https://github.com/LmeSzinc/AzurLaneAutoScript) to see task status and open its interface from the workbench. |

## Quick start

Use a Linux host with Git, Docker Engine and the **Docker Compose plugin 2.24.0 or newer**.
The host needs access to the container registry and a network path to your Android
device or ADB server.

> [!NOTE]
> This README tracks the `dev` branch. The installer pulls the published
> `ghcr.io/ange-katrina/scrcpygate:dev` image by default. The tag can move independently
> of your checkout. To run the exact source you cloned, use `./deploy.sh --build-from-source`
> in place of `./deploy.sh --install`.

```sh
git clone --branch dev --single-branch https://github.com/Ange-Katrina/ScrcpyGate.git
cd ScrcpyGate
docker compose version
./deploy.sh --install
```

The installer prepares the data directory, initializes the administrator account,
starts the service and waits for `/healthz`.

1. Save the generated password shown in the terminal on first install.
2. Open [http://127.0.0.1:5000](http://127.0.0.1:5000) on the Docker host.
3. Sign in as `admin`, change the initial password and [add your first device](#connect-a-device).

**Installing on a remote server?** The default bridge deployment listens on the
server's loopback interface. Run this on your computer, replacing `user@server`
with your SSH destination, then open the same local URL.

```sh
ssh -N -L 5000:127.0.0.1:5000 user@server
```

For shared access, configure an [HTTPS reverse proxy](#security-model).

## Connect a device

1. Enable debugging on an Android device you manage. For network ADB, make sure
   the device accepts ADB connections from the deployment network. Complete pairing
   first if your device requires it.
2. Open **Devices** (`/devices`) as an administrator. Choose **Add device** and enter
   the ADB address, for example `192.0.2.10:5555`. Use the actual connection port shown
   by Android. Accept the authorization prompt on the device if it appears.
3. Open **Users** (`/users`) to grant access to additional accounts. Give view-only
   access to people who only need to watch.
4. Open the workbench (`/mirror`), select the device and start viewing. Choose
   **Acquire control** before sending touch, keyboard or navigation commands.

**Using USB?** If the host already lists your phone in `adb devices`, follow the
[host network instructions](#host-network-and-usb) and use the device serial.

### Workbench controls

| Action | How it works |
| --- | --- |
| Navigate | Right-click for Back or wake, middle-click for Home. Use the toolbar on touch screens. |
| Enter text | Under **More → Text input**, choose the local input method for clipboard paste or the device input method for physical keystrokes. The active Android field must support paste for clipboard input. |
| Change orientation | Rotate the local picture or restore automatic orientation under **More**. The Android rotation setting stays unchanged. |
| Adjust quality | Select a preset in the display settings. A change may be deferred while other viewers share the stream. |

The configured FPS cap and target bitrate describe encoder settings. Actual frame
rate and bitrate vary with screen activity and device capabilities. A still screen
can produce very few frames. A resolution tier such as 720p preserves the device's
aspect ratio.

## Other installation options

Choose one deployment method per instance. The examples below assume a fresh
checkout and the default `./data` directory.

### Docker Compose

For a manually managed bridge deployment, prepare a writable data directory for
the container user and start the published image.

```sh
sudo install -d -m 700 -o 100 -g 101 ./data
docker compose up -d --pull always --wait
sudo cat ./data/initial_admin_password.txt
```

On a fresh database, the default configuration saves the generated password in
this private file. Changing or resetting the password removes the file. Startup
or periodic maintenance also removes it after 24 hours. An existing administrator
keeps their password.

Compose accepts a missing `.env` file. See the [configuration guide](docs/deployment/configuration.md)
for overrides or the [standalone Docker guide](docs/deployment/docker-run.md) for
deployments without Compose.

### Host network and USB

On Linux, use [compose.host.yaml](compose.host.yaml) to reach an ADB server on the
host's loopback interface. First confirm that `adb devices` on the host lists the
phone as `device`. Prepare the data directory as above and set these values in `.env`
**before starting the service**.

```dotenv
WEB_SCRCPY_BIND=127.0.0.1
WEB_SCRCPY_PORT=5000
ADB_SERVER_SOCKET=tcp:127.0.0.1:5037
```

```sh
docker compose -f compose.host.yaml up -d --pull always --wait
```

> [!WARNING]
> Host networking uses the host's interfaces directly. Without an explicit bind
> address, the host variant defaults to `0.0.0.0`. Keep ADB private and use
> `-f compose.host.yaml` for subsequent Compose commands on this instance.

## Configuration

| Location | What belongs here |
| --- | --- |
| [`.env.example`](.env.example) → `.env` | Host binding, port, data path, image reference, public URL and environment overrides. |
| [`config.example.yaml`](config.example.yaml) → `data/config.yaml` | Optional grouped application settings. Enable with `SCRCPYGATE_CONFIG_FILE=/app/data/config.yaml` in `.env`. |
| Admin console (`/admin`) | Accounts, device grants, login protection, quality profiles, notifications and role-specific workbench settings. |

For settings supported by all layers, saved admin overrides take precedence over
nonempty environment values, then YAML, then built-in defaults. Recreate the
container after changing `.env` so Compose passes the new values to the application.

### Security model

The browser connects to ScrcpyGate over HTTP and WebSocket. The gateway checks
device permissions and control ownership. Toolbar visibility only changes what
users see. Keep ADB endpoints on a private network.

- Terminate TLS at a reverse proxy that supports WebSocket upgrades. Set
  `PUBLIC_BASE_URL`, `ALLOWED_HOSTS` and `ALLOWED_ORIGINS` to match the public site.
- Set `SESSION_COOKIE_SECURE=true` for HTTPS. When enabling `TRUST_PROXY`, restrict
  `TRUSTED_PROXY_IPS` to the proxy addresses seen by the application.
- Follow the [proxy configuration example](docs/deployment/configuration.md#minimal-reverse-proxy-setup)
  and run `./deploy.sh --check-production` against your deployment's `.env`.
- Test geographic access rules in observation mode before enforcing them. An
  unavailable or stale database can block access in enforcement mode.

## Operations

Run `./deploy.sh` in an interactive terminal for the menu, or use
`./deploy.sh --help` for the full command list. These examples apply to the
installer-managed bridge deployment.

| Task | Command |
| --- | --- |
| Check the environment and service | `./deploy.sh --check` |
| Inspect status or recent logs | `./deploy.sh --status` · `./deploy.sh --logs 100` |
| Start, stop or restart | `./deploy.sh --start` · `./deploy.sh --stop` · `./deploy.sh --restart` |
| Create or list backups | `./deploy.sh --backup` · `./deploy.sh --list-backups` |
| Reset the administrator password | `./deploy.sh --reset-admin` |
| Remove the service and keep its data | `./deploy.sh --uninstall` |

### Backups and recovery

> [!IMPORTANT]
> Save **`.env` and `data/config.yaml` separately** if present. The current backup
> archive omits both files. A restore replaces the data directory and can remove
> a YAML configuration stored there. Keep a separate copy outside that directory.

Keep the SQLite database and its matching `.alas-token-encryption-key` together.
Protect backups like credentials and copy them off the deployment host. If an
online snapshot fails and the script falls back to a file copy, stop the service
and make a fresh backup before relying on it.

To restore, verify the archive and its checksum, preserve the current data and
configuration, then run `./deploy.sh --restore /path/to/backup.tar.gz`. Use
`--no-restart` if you need to put the YAML file back before starting the service.
Check the restored configuration and device access before discarding the old copy.

### Updates

For an existing, running installation, review the [published images](https://github.com/Ange-Katrina/ScrcpyGate/pkgs/container/scrcpygate)
and [backup notes](#backups-and-recovery) first. To follow the saved update source, run

```sh
./deploy.sh --update
```

To select an image explicitly, use `./deploy.sh --update --image IMAGE_REFERENCE`.
Use a published digest for a reproducible deployment. The updater checks service
health and attempts to restore the previous image if the replacement fails.

**Image rollback leaves database changes in place.** An incompatible migration may
require the matching data backup. Updating the image also leaves the host's
deployment script and Compose files unchanged. Review those files separately
when upgrading across releases.

## Troubleshooting

| Symptom | First check |
| --- | --- |
| The login page only opens on the server | Use the SSH tunnel in [Quick start](#quick-start) or configure the public proxy. |
| The administrator sees a device but a user cannot | Check that account's device grants and expiry date in **Users**. |
| A phone stays offline | Check the ADB address, authorization prompt and reachability from the selected Docker network. For USB, check the host ADB server and serial. |
| The page loads but video fails behind a proxy | Verify WebSocket upgrades and the exact public origin, including scheme and port. |
| The container reports a permission error on `.init-db.lock` | Check that the mounted data directory is writable by UID 100 and GID 101. |
| Geographic rules block administrator access | Run `./deploy.sh --geo-off` on the host, then review the policy and database status. |

## Development (uvicorn)

For local development, use Python 3.12, install ADB on the host and run from the
repository root. Use a separate data directory for development.

```sh
python3.12 -m venv .venv
. .venv/bin/activate
python -m pip install -r requirements-dev.txt
export WEB_SCRCPY_DATA_DIR="$HOME/.local/share/scrcpygate-dev"
export PUBLIC_BASE_URL=http://127.0.0.1:5000
export ALLOWED_HOSTS=127.0.0.1,localhost
export SESSION_COOKIE_SECURE=false
python -m uvicorn app.main:app --host 127.0.0.1 --port 5000
```

Direct Uvicorn runs read the process environment. Export any overrides you need
from the [configuration reference](docs/deployment/configuration.md). The static
frontend requires no build step.

[Contributing](CONTRIBUTING.md) · [UI layout](docs/contributing/ui-layout.md) ·
[CI and releases](docs/deployment/ci-cd.md) · [Report a vulnerability](SECURITY.md)

Licensed under [Apache 2.0](LICENSE). See [third-party notices](THIRD_PARTY.md)
for bundled software and licenses.
