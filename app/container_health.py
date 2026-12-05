"""Container-local health check that follows the configured listen address."""
import ipaddress
import re
import urllib.request

from .config import env_int, env_str
from .config_defaults import DEFAULTS

_INTERNAL_BIND_NAME = "WEB_SCRCPY_INTERNAL_BIND"
_INTERNAL_PORT_NAME = "WEB_SCRCPY_INTERNAL_PORT"
_PUBLIC_BIND_NAME = "WEB_SCRCPY_BIND"
_PUBLIC_PORT_NAME = "WEB_SCRCPY_PORT"


def health_url() -> str:
    host = env_str(_INTERNAL_BIND_NAME, "")
    if not host:
        host = env_str(_PUBLIC_BIND_NAME, DEFAULTS["WEB_SCRCPY_INTERNAL_BIND"])
    host = host or DEFAULTS["WEB_SCRCPY_INTERNAL_BIND"]
    if host == "0.0.0.0":
        host = "127.0.0.1"
    elif host == "::":
        host = "::1"
    try:
        address = ipaddress.ip_address(host)
    except ValueError:
        if not re.fullmatch(r"[A-Za-z0-9_][A-Za-z0-9_.-]*", host):
            raise ValueError("invalid health host") from None
    else:
        host = f"[{address}]" if address.version == 6 else str(address)
    port = env_int(_INTERNAL_PORT_NAME, 0)
    if port == 0:
        port = env_int(_PUBLIC_PORT_NAME, DEFAULTS["WEB_SCRCPY_INTERNAL_PORT"])
    if not 1 <= port <= 65535:
        raise ValueError("invalid health port")
    return f"http://{host}:{port}/healthz"


def main() -> int:
    try:
        # Proxy settings must not redirect a container-local health check.
        opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
        with opener.open(health_url(), timeout=3) as response:
            return 0 if response.status == 200 else 1
    except Exception:
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
