"""Read-only preflight for the isolated LAN preset on the Linux Docker host."""

import argparse
import ipaddress
import json
import os
from pathlib import Path
import platform
import stat
import subprocess
import sys


ROOT = Path(__file__).resolve().parent.parent
PROJECT = "scrcpygate-rtc-lab"
LAB_ADB_SOCKET = "localfilesystem:/tmp/scrcpygate-rtc-lab-adb.sock"
BRIDGE_MACHINES = {"x86_64": 62, "amd64": 62, "aarch64": 183, "arm64": 183}


class PreflightError(ValueError):
    pass


def command(argv, hint):
    try:
        result = subprocess.run(argv, cwd=ROOT, stdin=subprocess.DEVNULL, capture_output=True,
                                text=True, timeout=12, check=True)
    except (OSError, subprocess.SubprocessError):
        # Compose output can contain exported credentials. Report only a fixed hint.
        raise PreflightError(hint) from None
    return result.stdout


def compose_model(env_file):
    if not env_file.is_file():
        raise PreflightError("Copy rtc/env.lan.example to .env.rtc-lab and fill in the two required addresses.")
    endpoint = os.getenv("DOCKER_HOST", "") if not os.getenv("DOCKER_CONTEXT") else ""
    if not endpoint:
        endpoint = command(["docker", "context", "inspect", "--format", "{{.Endpoints.docker.Host}}"],
                           "Cannot read the local Docker context. Run this on the Docker host.")
    if not endpoint.strip().startswith("unix://"):
        raise PreflightError("The LAN preset requires local Linux Docker, not a remote Docker context.")
    result = command(
        ["docker", "compose", "--project-name", PROJECT, "--env-file", str(env_file),
         "-f", "compose.build.yaml", "-f", "compose.rtc.yaml", "-f", "compose.rtc.lan.yaml",
         "config", "--format", "json"],
        "Cannot render the LAN preset. Check Docker Compose 2.24+ and the two required .env.rtc-lab settings.",
    )
    return json.loads(result)


def private_lan_ip(value, name):
    try:
        ip = ipaddress.IPv4Address(value or "")
    except (ValueError, TypeError):
        raise PreflightError(f"{name} must be a literal LAN IPv4 address.") from None
    if not ip.is_private or ip.is_loopback or ip.is_unspecified or ip.is_link_local or ip.is_reserved:
        raise PreflightError(f"{name} must be a private LAN IPv4, not a loopback or public address.")
    return str(ip)


def port_number(value, name, minimum=1):
    if not value.isascii() or not value.isdecimal() or len(value) > 5 or not minimum <= int(value) <= 65535:
        raise PreflightError(f"{name} must be a decimal port from {minimum} to 65535.")
    return int(value)


def verify_helper(path, expected_machine, *, execute):
    hint = f"{path.name}: run 'sh rtc/build.sh' on this host and retry."
    required_mode = 0o005 if execute else 0o004
    try:
        mode = path.stat().st_mode
        if not stat.S_ISREG(mode) or mode & required_mode != required_mode:
            raise PreflightError(f"Missing read/execute permissions for the container user on {hint}")
        with path.open("rb") as binary:
            hdr = binary.read(64)
    except OSError:
        raise PreflightError(f"Missing or unreadable {hint}") from None
    if len(hdr) != 64 or hdr[:6] != b"\x7fELF\x02\x01" or int.from_bytes(hdr[18:20], "little") != expected_machine:
        raise PreflightError(f"Wrong ELF architecture for {hint}")


def preflight(env_file):
    machine = BRIDGE_MACHINES.get(platform.machine().lower())
    if platform.system() != "Linux" or not machine:
        raise PreflightError("Run this check on the actual Linux amd64/arm64 Docker host.")

    model = compose_model(env_file)
    service = model["services"]["scrcpygate"]
    env = service["environment"]
    if any(env.get(k) for k in ("INITIAL_ADMIN_PASSWORD", "INITIAL_ADMIN_PASSWORD_FILE",
                                "ALAS_TOKEN_ENCRYPTION_KEY", "ALAS_TOKEN_ENCRYPTION_KEY_PREVIOUS",
                                "GEO_LICENSE_KEY", "GEO_LICENSE_KEY_PREVIOUS", "GEO_LICENSE_KEY_FILE",
                                "SCRCPYGATE_CONFIG_FILE")) or service.get("build", {}).get("args", {}).get("PIP_INDEX_URL"):
        raise PreflightError("The LAN preset must not inherit deployment credentials or runtime files.")
    volumes = {volume["target"]: volume for volume in service["volumes"]}
    data = volumes.get("/app/data", {})
    helpers = volumes.get("/opt/scrcpygate-rtc", {})
    if (model["name"] != PROJECT or service.get("network_mode") != "host" or service.get("ports")
            or env.get("WEB_SCRCPY_INTERNAL_BIND") != "127.0.0.1"
            or env.get("ADB_SERVER_SOCKET") != LAB_ADB_SOCKET
            or data.get("type") != "volume" or data.get("source") != "rtc-lab-data"
            or model["volumes"]["rtc-lab-data"]["name"] != f"{PROJECT}_rtc-lab-data"
            or helpers.get("type") != "bind" or not helpers.get("read_only")
            or Path(helpers.get("source", "")).resolve() != ROOT / "build" / "rtc"):
        raise PreflightError("The rendered preset no longer isolates its data, loopback HTTP, ADB and helper mount.")

    device, sep, port = env.get("SG_RTC_TARGET", "").rpartition(":")
    if not sep:
        raise PreflightError("Set SG_RTC_LAB_TARGET to the device's IPv4:ADB-connection-port.")
    device = private_lan_ip(device, "SG_RTC_LAB_TARGET")
    port_number(port, "ADB connection port")
    gateway = private_lan_ip(env.get("SG_RTC_IPS"), "SG_RTC_LAB_LAN_IP")
    if gateway == device:
        raise PreflightError("SG_RTC_LAB_LAN_IP is the gateway address, not the Android device address.")
    local = json.loads(command(["ip", "-j", "-4", "addr", "show", "up"],
                               "Cannot read local IPv4 interfaces. Install iproute2 on the Docker host."))
    if not any(info.get("local") == gateway for interface in local for info in interface.get("addr_info", [])):
        raise PreflightError("SG_RTC_LAB_LAN_IP is not on an active host interface; run 'ip -br -4 addr show up'.")

    http_port = port_number(env.get("WEB_SCRCPY_INTERNAL_PORT", ""), "SG_RTC_LAB_HTTP_PORT", minimum=1024)
    if command(["ss", "-H", "-ltn", f"sport = :{http_port}"],
               "Cannot inspect local TCP listeners. Install iproute2 on the Docker host.").strip():
        raise PreflightError("The lab HTTP port already has a listener. Choose a free SG_RTC_LAB_HTTP_PORT.")
    udp_port = port_number(env.get("SG_RTC_UDP_PORT", "5001"), "SG_RTC_UDP_PORT")
    if command(["ss", "-H", "-lun", f"sport = :{udp_port}"],
               "Cannot inspect local UDP listeners. Install iproute2 on the Docker host.").strip():
        raise PreflightError("The gateway UDP port already has a listener. Choose a free SG_RTC_UDP_PORT.")
    helper_dir = ROOT / "build" / "rtc"
    verify_helper(helper_dir / "sg-bridge", machine, execute=True)
    verify_helper(helper_dir / "sg-android", 183, execute=False)
    verify_helper(helper_dir / "sg-android-amd64", 62, execute=False)
    return http_port


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--env-file", type=Path, default=ROOT / ".env.rtc-lab")
    args = parser.parse_args()
    try:
        port = preflight(args.env_file.resolve())
    except PreflightError as exc:
        print(f"LAN preflight failed: {exc}", file=sys.stderr)
        return 1
    except (KeyError, TypeError, AttributeError, json.JSONDecodeError):
        print("LAN preflight failed: unexpected Compose model or iproute2 output.", file=sys.stderr)
        return 1
    print(f"LAN preflight OK: local prerequisites checked (HTTP 127.0.0.1:{port}).")
    print("No device contacted. ADB authorization and end-to-end UDP still need an on-device test.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
