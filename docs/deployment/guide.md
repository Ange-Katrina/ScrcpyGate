# Deployment and user guide

[Back to README](../../README.md) · [简体中文](guide.zh.md)

## Quick start

Use Docker Engine with Compose 2.24+ in the directory containing the Compose files. By default the host listens on `127.0.0.1:5000` only. For remote setup, keep this tunnel open on your computer and visit [the login page](http://127.0.0.1:5000). If you have already configured an HTTPS URL, use that address.

```sh
ssh -N -L 5000:127.0.0.1:5000 user@server
```

### Docker Compose

Download `compose.yaml` as shown in [Quick start](../../README.md#quick-start). For the full project, put `compose.full.yaml` in the same directory. Compose pulls the gateway from `ghcr.io/neanc/scrcpygate:latest` for Linux amd64 or arm64.

| Goal | Start | First setup |
| --- | --- | --- |
| Use a phone or emulator you already have | `docker compose up -d --wait` | Add the device and optionally enable ALAS |
| Include an emulator and ALAS | `docker compose -f compose.full.yaml up -d --wait` | Automatically bind `admin → ReDroid → alas` |

Choose one command. The projects are `scrcpygate` and `scrcpygate-full`. Each runs independently. The commands below and the admin recovery prompts assume the standalone gateway. For the full project, add `-f compose.full.yaml` after `docker compose` in every command, including password retrieval, logging and shutdown.

```sh
docker compose ps
docker compose exec scrcpygate cat /app/data/initial_admin_password.txt
```

Sign in as `admin` and change the password. This removes the password file. To reset a forgotten admin password, run the following command in a private terminal and store the output securely.

```sh
docker compose exec -e SCRCPYGATE_SHOW_GENERATED_PASSWORD=true scrcpygate /app/bin/scrcpygate reset-admin
```

### First boot of the full project

- Use an x86_64 Linux host with BinderFS and PSI. Only ReDroid runs with `privileged` access. Check that the host permits privileged Android containers. Multiple instances cannot share one legacy set of Binder devices.
- When creating the first admin, ScrcpyGate generates an internal token, stores an encrypted copy, and sets the endpoint to `http://alas:22267`. The gateway extracts its companion module into the `link` volume. ALAS reads both the module and token from this read-only mount. An existing admin prevents reinitialization of the gateway bindings and credentials.
- [NEANC's Docker environment](https://github.com/NEANC/Linux-X86-Conda-or-Pixi-ALAS/tree/master/Docker) supplies `ghcr.io/neanc/alas-pixi-alpine:latest`. First boot needs registry and GitHub access to clone [AzurLaneAutoScript](https://github.com/LmeSzinc/AzurLaneAutoScript) into the empty volume and prepare `config/alas.json` for `redroid:5555`. The ALAS health check allows up to 30 minutes for the first download and reports readiness as soon as the API responds. Subsequent starts reuse the source and profile.
- Once all services are healthy, open ReDroid in the workbench. A fresh installation starts the ALAS interface and companion API. Game installation, sign-in and task execution remain manual.

## Connect a device

In **Devices → Add device**, enter an ADB address. The display name is optional. Saving attempts a connection. Select the online device and acquire control to interact. Grant each regular user the required device permissions separately.

| Device | What to enter |
| --- | --- |
| Network ADB on port 5555 | An IP such as `192.168.1.30` |
| Custom port or service on a shared Docker network | `192.168.1.30:37121` or `emulator:5555` |
| Android wireless debugging | Pair inside the gateway first, then enter the connection port shown on Android |

```sh
docker compose exec scrcpygate adb pair 192.168.1.30:37001
docker compose exec scrcpygate adb devices -l
```

Replace the example pairing and connection ports with the two ports shown on the phone. If authorization is pending, approve it on the device. For an unreachable device, check the route, firewall and debugging port from the container. For USB, give the gateway access to the ADB server that sees the phone and enter the listed serial. The default project has no USB mount.

### Workbench controls

| Action | How it works |
| --- | --- |
| Navigate | Right-click for Back or wake, middle-click for Home. Use the toolbar on touch screens. |
| Multi-touch | After acquiring control, pinch to zoom or hold two spots while dragging with a third finger. Lifting one finger leaves the others active. Up to 10 simultaneous touches are supported, depending on your touch screen and browser. Switching tabs or rotating the view ends the current gesture. |
| Enter text | Under **More → Text input**, choose the local input method for clipboard paste or the device input method for physical keystrokes. The active Android field must support paste for clipboard input. |
| Change orientation | Rotate the local picture or restore automatic orientation under **More**. The Android rotation setting stays unchanged. |
| Adjust quality | Select a preset in the display settings. A change may be deferred while other viewers share the stream. |

The configured FPS cap and target bitrate describe encoder settings. Actual frame
rate and bitrate vary with screen activity and device capabilities. A still screen
can produce very few frames. A resolution tier such as 720p preserves the device's
aspect ratio.

## Connect ALAS

The full project is already connected. In the standalone project, ALAS starts disabled. Administrators can set it up manually or skip the wizard. Disabling ALAS hides its workbench controls and keeps the connection and bindings for later use.

### 1. Prepare the Runtime on the ALAS host

Existing Runtime addresses, tokens and bindings remain valid. The offline package contains no credentials or ALAS installation. Its module runs under the existing ALAS interpreter and shares the native WebUI process and port. It supports the authenticated `/api/gyre` endpoints without the desktop client.

1. Download the package from **ALAS management** and extract it beside ALAS. The image contains the prebuilt ZIP. When running directly from source, create `build` at the repository root, then use Go 1.27 and a POSIX shell or PowerShell 7.4+ to run `go -C server run ./cmd/alas-package > build/alas-runtime.zip`.
2. Set `ALAS_PYTHON` to the existing ALAS interpreter. Run `start.cmd init D:/ALAS` on Windows or `sh start.sh init /srv/ALAS` on Linux. Initialization writes private `config.json` only. The default is `127.0.0.1:22267`. Use `--host` for a protected LAN interface. For Compose, adapt the bundled override to the existing service.
3. Stop the original WebUI before running `start.cmd start` or `sh start.sh start`. Verify the address and `api_token` in the setup wizard. Restrict direct panel access and use HTTPS or a secure tunnel across untrusted networks.
4. For upgrades, back up the old entrypoint and settings, verify `manifest.json` in a fresh directory, then securely copy `config.json`. Stop the old process before starting the replacement. If verification fails, stop the replacement and restore the previous entrypoint.

### 2. Choose an address reachable from ScrcpyGate

Replace the example host and port below with your own. Enter only the scheme, host and port. ScrcpyGate appends the API path.

| Deployment | Example Runtime URL |
| --- | --- |
| ALAS runs on another LAN machine or on the host of a bridge container | `http://192.168.1.20:22267` with the Runtime listening on a reachable private interface |
| Both containers share a Docker network and the Runtime service is named `alas` | `http://alas:22267` using the internal service port |
| ScrcpyGate uses host networking and the Runtime runs on that host | `http://127.0.0.1:22267` |

In bridge mode, `127.0.0.1` refers to the ScrcpyGate container itself. Restrict access to the Runtime port and use trusted HTTPS across untrusted networks. Keep the token out of the URL.

### 3. Save and verify the connection

As an administrator, open **ALAS management → Connection settings** (`/alas`). Enable the ALAS service and turn on **Show ALAS in the workbench** if you want the shortcut.

![ALAS connection settings with an example address and the token omitted](../assets/screenshots/en-US-alas.png)

Enter the **Runtime URL** and **API Token**, then click **Save settings**. Reopen the panel and click **Test connection**. After a successful check, refresh the configuration catalog and confirm that the expected names appear.

> [!IMPORTANT]
> The test uses the address in the form and the **previously saved token**. Save a new or rotated token before testing. Leaving the field blank preserves the stored token. The remote API token and the local ScrcpyGate encryption key serve different purposes.

### 4. Grant access to a regular user

In **Users & ownership**, select a user and click **Add binding**. Choose a device and Runtime configuration. Verify device viewing permission, review **Run and edit** and the default selection, then click **Create binding**. Multiple users can share a configuration on the same device. Permissions and defaults are per user. Changes to the shared configuration affect everyone using it. Administrators can access ALAS without creating a user binding for themselves.

Sharing preserves the existing OnePush recipient. Review personal notification targets on older configurations. Back up data before upgrading. If you roll back to a single-owner version, restore the pre-upgrade backup because the older startup migration removes shared grants.

Sign in as the user, select the linked device and open ALAS in the workbench. Check the configuration name and task status. If only administrators see the configuration, verify ownership, device viewing permission and workbench visibility.

### Connection troubleshooting

| Symptom | What to check |
| --- | --- |
| Timeout or unreachable Runtime | Check the listener, port and firewall from the ScrcpyGate network. For a denied destination, review `ALAS_ALLOWED_HOSTS` and `ALAS_ALLOWED_CIDRS`. For a fixed LAN address, restrict the network list with a value such as `ALAS_ALLOWED_CIDRS=192.168.1.20/32`. Recreate the container after editing `.env`. |
| Missing or invalid token | Save the API token used by the running Runtime and test again. For a decryption error, restore the `.alas-token-encryption-key` that belongs with the database. |
| Web page loads but the catalog is empty | Check that the companion launcher started the correct ALAS instance and that any reverse proxy forwards `/api/gyre/status` and `/api/gyre/configs`. |

## Security model

For a public HTTPS endpoint set the actual browser URL in the root `.env`. Include a nonstandard port if applicable.

```dotenv
PUBLIC_BASE_URL=https://gate.example.com
```

Add this location to a TLS-enabled Nginx server on the Docker host. It replaces incoming forwarding headers and serves the gateway at the root of the domain.

```nginx
location / {
    proxy_pass http://127.0.0.1:5000;
    proxy_http_version 1.1;
    proxy_set_header Host $http_host;
    proxy_set_header X-Forwarded-Proto $scheme;
    proxy_set_header X-Forwarded-For $remote_addr;
    proxy_set_header Upgrade $http_upgrade;
    proxy_set_header Connection "upgrade";
    proxy_read_timeout 3600s;
}
```

Run `docker compose up -d --wait scrcpygate`, check and reload Nginx, then sign in via the domain and verify streaming and control. HTTPS enables Secure cookies. The default host proxy setup trusts only the host end of the Docker bridge. See [optional settings](configuration.md) for other proxy locations.

Expose only the proxy. Keep ADB, ALAS and the internal token private. Video and controls work over WebSockets by default. See [WebRTC](../../rtc/README.md) for optional direct UDP transport.

## Operations

### Backups and recovery

Run `docker compose stop` before taking a consistent snapshot or archive. Use `docker compose config --volumes` to list volume keys. Physical names normally start with the project name followed by an underscore.

| Volume | Contents |
| --- | --- |
| `data` | Databases, encryption key, ADB identity and history |
| `link` | Internal token and ALAS companion module for the full project |
| `alas` | ALAS source, environment and user profiles |
| `redroid` | Android user data |

Save `.env`, external keys and custom bind mounts separately. Restrict access to backups. Restore all volumes from the same snapshot with their permissions intact, then start the same project. An existing admin prevents reissuing a missing `link` token. Avoid `docker compose down -v` during maintenance because it deletes project volumes.

Older bind mounts require explicit migration. Stop the old service and copy the complete directory. Set `WEB_SCRCPY_DATA_HOST=/srv/scrcpygate/data-copy` in `.env` and grant the container's `app` user read and write access. Verify encryption keys, ADB identity and the database on the copy. Never have two instances write the same data.

### Updates

Stop and back up the project. Update the matching Compose files and [pull the image](ci-cd.md#deploy-manually). For the full project, recreate ALAS to load the new module. The ALAS source and profiles remain in their volume. Verify login, device access and streaming. To roll back, restore the previous image, Compose files and matching data snapshot.

## Troubleshooting

| Symptom | Action |
| --- | --- |
| Cannot open port 5000 remotely | Use SSH or the HTTPS proxy for the loopback listener |
| Redirected back to login | Check the URL against `PUBLIC_BASE_URL`, forwarded Host and scheme, and trusted proxy IP |
| Page works but streaming disconnects | Check WebSocket upgrade headers, idle timeout and device authorization |
| Full startup takes a long time | Check `docker compose -f compose.full.yaml logs --tail 80 alas redroid` for clone, kernel or Android startup issues |
| Switching projects looks like a fresh install | Check project name, volumes and `WEB_SCRCPY_DATA_HOST` before removing anything |

## Development

With Go 1.27 and Android Platform Tools installed, run from the repository root using a separate local data directory. See the [Windows guide](../../server/PREVIEW.md) for packaging.

```sh
mkdir -p build
go -C server build -o ../build/scrcpygate ./cmd/scrcpygate
WEB_SCRCPY_INTERNAL_BIND=127.0.0.1 WEB_SCRCPY_DATA_DIR=./build/dev-data ./build/scrcpygate serve
```

[Contributing](../../CONTRIBUTING.md) · [UI layout](../contributing/ui-layout.md) · [CI and releases](ci-cd.md) · [Report a vulnerability](../../SECURITY.md)
