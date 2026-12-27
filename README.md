<div align="center">

<img src="docs/assets/logo.svg" width="88" height="88" alt="ScrcpyGate logo">

# ScrcpyGate

**Share Android devices in a browser. Many viewers, one controller per device.**

[![Builds](https://github.com/NEANC/ScrcpyGate/actions/workflows/Builds.yml/badge.svg?branch=master)](https://github.com/NEANC/ScrcpyGate/actions/workflows/Builds.yml?query=branch%3Amaster)
[![Container](https://img.shields.io/badge/GHCR-amd64%20%7C%20arm64-2496ED.svg)](https://github.com/users/NEANC/packages/container/package/scrcpygate)
[![License](https://img.shields.io/badge/license-Apache--2.0-blue.svg)](LICENSE)

English · [简体中文](README.zh.md)

[Quick start](#quick-start) · [Screenshots](#screenshots) · [Connect ALAS](#connect-alas) · [Docs](#docs) · [Get help](#support-and-credits)

</div>

[NEANC](https://github.com/NEANC/ScrcpyGate) maintains this fork of [Ange-Katrina/ScrcpyGate](https://github.com/Ange-Katrina/ScrcpyGate) independently.

ScrcpyGate is a self-hosted [scrcpy](https://github.com/Genymobile/scrcpy) gateway for Android phones and emulators. Connect devices to one server, then give teammates access to the ones they need. Each viewer needs only a browser.

![ScrcpyGate workbench with a device list, live stream and control toolbar](docs/assets/screenshots/en-US-mirror.webp)

*Captured from a running ScrcpyGate instance with simulated devices and test video. The displayed performance figures are illustrative.*

## Quick start

Use Docker Engine with Compose 2.24+ in an empty directory. **Choose one deployment.** Compose pulls `ghcr.io/neanc/scrcpygate:latest`. No source checkout or `.env` file is needed. The last command in each block shows the initial password.

### Gateway only

Use [compose.yaml](compose.yaml) with an existing emulator or phone. Only ScrcpyGate starts. ALAS is off by default.

```sh
curl -fLO https://raw.githubusercontent.com/NEANC/ScrcpyGate/master/compose.yaml
docker compose up -d --wait
docker compose exec scrcpygate cat /app/data/initial_admin_password.txt
```

In **Devices → Add device**, enter an ADB address. A bare IP uses port `5555`. The name is optional. For wireless debugging use the device's connection port and accept the authorization prompt. You can [connect ALAS](#connect-alas) later.

### Gateway, ALAS and ReDroid

Use [compose.full.yaml](compose.full.yaml) on an x86_64 Linux host with BinderFS and PSI. Only ReDroid runs privileged. The first boot downloads [ALAS](https://github.com/LmeSzinc/AzurLaneAutoScript) from GitHub and runs it with [NEANC's Pixi Docker image](https://github.com/NEANC/Linux-X86-Conda-or-Pixi-ALAS/tree/master/Docker).

```sh
curl -fLO https://raw.githubusercontent.com/NEANC/ScrcpyGate/master/compose.yaml
curl -fLO https://raw.githubusercontent.com/NEANC/ScrcpyGate/master/compose.full.yaml
docker compose -f compose.full.yaml up -d --wait
docker compose -f compose.full.yaml exec scrcpygate cat /app/data/initial_admin_password.txt
```

A fresh installation generates an internal token and binds the `ReDroid` device and default `alas` profile to `admin`. No game is installed or started. The two projects use separate data volumes and the same default host port.

### Sign in and share access

Open [127.0.0.1:5000](http://127.0.0.1:5000) as `admin` and change the password. This removes the initial password file. Use an [SSH tunnel](docs/deployment/guide.md#quick-start) for remote setup. Select a device in the workbench to view it and acquire control for input.

For external access, proxy HTTPS and WebSockets to `127.0.0.1:5000`. Set `PUBLIC_BASE_URL=https://gate.example.com` in `.env` using your own URL and recreate the gateway. Keep ADB, ALAS and UDP ports private. [See the Nginx example](docs/deployment/guide.md#security-model).

## Screenshots

| Grid view | Device management |
| :---: | :---: |
| ![Four test streams in the grid](docs/assets/screenshots/en-US-grid.webp) | ![Connection status and streaming parameters for a device](docs/assets/screenshots/en-US-devices.webp) |
| **Quality and transport** | **Workbench layout** |
| ![Resolution, frame rate and bitrate controls](docs/assets/screenshots/en-US-quality.webp) | ![Toolbar and status bar settings by role](docs/assets/screenshots/en-US-mirror-admin.webp) |

- **Watch together and take turns.** Grant view and control permissions separately for each device and set account expiry dates. Other viewers stay connected while one person interacts.
- **Find the device that needs attention.** Check live screens and connection status in the grid, then open a single view to take control.
- **Match quality to your connection.** Pick a preset and a fullscreen preference. A still screen can stream well below the configured frame rate cap.
- **Follow automation tasks.** Optionally connect [ALAS](https://github.com/LmeSzinc/AzurLaneAutoScript) to check task status and open its interface from the workbench.

## Connect ALAS

The full deployment is already connected. To add ALAS to a standalone gateway, download the offline ZIP from **ALAS management**. Extract it beside an existing [ALAS](https://github.com/LmeSzinc/AzurLaneAutoScript) installation and run the launcher with the ALAS Python interpreter. Existing Runtime addresses, tokens and bindings remain usable. No Gyre desktop client is required.

Choose **Connection settings → Setup wizard → Enter manually**. Verify the address and token, then bind each account to its device and configuration. See [installation, upgrades and rollback](docs/deployment/guide.md).

The workbench opens the native ALAS interface in a floating window. ScrcpyGate checks the device and configuration binding for regular users. The optional Runtime field API is independent of this interface.

[See network examples, user bindings and troubleshooting →](docs/deployment/guide.md#connect-alas)

## How it works

```mermaid
flowchart LR
    B["Browser"] <-->|HTTPS / WSS| P["Reverse proxy"]
    P <-->|HTTP / WS| S["ScrcpyGate · 5000"]
    S <-->|ADB| D["ReDroid or your device"]
    S -.->|Internal token| A["Optional ALAS"]
    A -.->|On demand| D
```

The server starts scrcpy on the device over ADB and shares the H.264 stream with connected browsers. It checks device permissions and control ownership before forwarding input.

### Automatic network preset

Select **Auto** in the network presets and save before starting a new stream.
Set the per-device upload budget in the encoder settings or with
`SG_AUTO_UPLINK_MBPS` (default 10). For example, three viewers share 80% of
10 Mbps, giving a target of up to 2.6 Mbps each. Divide a shared uplink among
simultaneously active devices when assigning budgets. This is a target, not
a traffic shaper or an Internet speed test.

Auto uses the modified scrcpy 5.1 server documented in THIRD_PARTY.md.
The shared encoder responds to viewer count, measured compressed output,
WebSocket round-trip delay, queue pressure and browser WebRTC packet loss.
Viewers that do not answer probes still count toward the shared budget and
queue checks. A lone missed reply does not reduce quality when another
viewer has fresh, healthy feedback. Measured congestion still applies and
recovery is gradual. No playback buffering, resolution or frame-rate changes are
requested. Some hardware encoders may ignore runtime bitrate requests.

By default (`SG_AUTO_RATE_POLICY=shared`), a viewer with sustained high RTT
or reported WebRTC loss can lower the shared target. With `controller_first`,
a uniquely bound, probe-capable controller's feedback takes precedence over
spectators' network reports. All viewers still count toward the budget and
server queue/drop checks. See [configuration and rollback](docs/deployment/configuration.md#automatic-bitrate-feedback).
Select a fixed network preset or follow the quality target to disable automatic
bitrate on the next stream. Go raw streams and Python WebRTC keep keyframe requests enabled.

## Docs

| Task | Guides |
| --- | --- |
| Deploy and connect | [Installation guide](docs/deployment/guide.md) · [Docker Compose](docs/deployment/guide.md#docker-compose) · [Standalone Docker](docs/deployment/docker-run.md) |
| Use the workbench | [Keyboard, mouse and rotation](docs/deployment/guide.md#workbench-controls) · [UI layout](docs/contributing/ui-layout.md) |
| Configure access | [Optional settings](docs/deployment/configuration.md) · [Reverse proxy](docs/deployment/guide.md#security-model) |
| Maintain a deployment | [Backups and recovery](docs/deployment/guide.md#backups-and-recovery) · [Updates](docs/deployment/guide.md#updates) · [Troubleshooting](docs/deployment/guide.md#troubleshooting) |
| Contribute | [Local development](docs/deployment/guide.md#development) · [Contributing](CONTRIBUTING.md) · [CI and releases](docs/deployment/ci-cd.md) |

> [!IMPORTANT]
> **Upgrading to 3.0.0** — Compose now pulls a prebuilt Go gateway. Update the Compose files together and keep both files for the full deployment. Stop the project and back up every volume, `.env` and external keys before upgrading. Test migration from an older bind mount on a copy.

## Support and credits

When contacting the [maintainer](https://github.com/NEANC), include the image version and reproduction steps. Remove device addresses, account details and secrets first. Report vulnerabilities privately through the [security policy](SECURITY.md).

Built with [scrcpy](https://github.com/Genymobile/scrcpy), [FastAPI](https://github.com/fastapi/fastapi) and [Lucide](https://lucide.dev/). ScrcpyGate is licensed under [Apache 2.0](LICENSE). See [third-party notices](THIRD_PARTY.md) for bundled components.
