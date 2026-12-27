"""Run on disposable Linux CI runners. Never read the operator's .env or data."""
import http.cookiejar
import json
import os
from pathlib import Path
import secrets
import shutil
import subprocess
import sys
import tempfile
import urllib.error
import urllib.request


def authenticate(base, password, replacement=None, *, rejected=False, remember=False, setup=False):
    """Exercise the real login, cookie and password policies."""
    jar = http.cookiejar.CookieJar()
    client = urllib.request.build_opener(
        urllib.request.ProxyHandler({}), urllib.request.HTTPCookieProcessor(jar)
    )

    def request(path, body, token=None):
        """Send a same-origin JSON request."""
        headers = {"Content-Type": "application/json", "Origin": base}
        if token:
            headers["X-CSRF-Token"] = token
        req = urllib.request.Request(
            base + path, json.dumps(body).encode(), headers, method="PUT" if token else "POST"
        )
        with client.open(req, timeout=15) as response:
            return json.load(response)

    with client.open(base + "/api/auth/challenge?status=1", timeout=15) as response:
        if json.load(response)["setup_required"] != setup:
            raise RuntimeError("Unexpected administrator setup state")
    login = {"username": "admin", "password": password, "remember": remember}
    if setup:
        login["confirm_password"] = password
    try:
        session = request("/api/auth/login", login)
    except urllib.error.HTTPError as exc:
        if rejected and exc.code == 401 and json.load(exc).get("code") == "AUTH_INVALID":
            return
        raise
    if rejected or not session.get("csrf_token"):
        raise RuntimeError("Unexpected login result")
    if session["user"]["must_change_password"]:
        raise RuntimeError("Unexpected initial password policy")
    if not any(cookie.discard != remember for cookie in jar):
        raise RuntimeError("Unexpected session cookie persistence")
    if replacement:
        result = request("/api/account/password", {
            "current_password": password, "new_password": replacement, "confirm_password": replacement,
        }, session["csrf_token"])
        if not result.get("ok"):
            raise RuntimeError("Password change failed")
    return client


def check(root, image, port, configured):
    """Recreate a gateway twice, preserving only the named volume."""
    project = "sg-" + secrets.token_hex(6)
    base = f"http://127.0.0.1:{port}"
    env = {
        "PATH": os.environ["PATH"], "HOME": os.environ["HOME"],
        "WEB_SCRCPY_PORT": str(port), "PUBLIC_BASE_URL": base, "SCRCPYGATE_IMAGE": image,
    }
    if configured:
        env["INITIAL_ADMIN_PASSWORD"] = configured
        (root / "compose.override.yaml").write_text("services:\n  scrcpygate:\n    environment: [INITIAL_ADMIN_PASSWORD]\n")

    def compose(*args):
        """Scope every command to this disposable project."""
        subprocess.run(["docker", "compose", "-p", project, *args], cwd=root, env=env, check=True)

    def start():
        """Use the exact image already verified by CI."""
        compose("up", "-d", "--force-recreate", "--no-build", "--pull", "never",
                "--wait", "--wait-timeout", "120")

    try:
        start()
        compose("exec", "-T", "scrcpygate", "test", "!", "-e", "/app/data/initial_admin_password.txt")
        password = configured or secrets.token_urlsafe(24)
        authenticate(base, password, setup=not configured)
        if configured:
            env["INITIAL_ADMIN_PASSWORD"] = secrets.token_urlsafe(24)
        start()
        replacement = secrets.token_urlsafe(24)
        authenticate(base, password, replacement)
        remembered = authenticate(base, replacement, remember=True)
        print("Recreating the gateway after password change", flush=True)
        start()
        compose("exec", "-T", "scrcpygate", "test", "!", "-e", "/app/data/initial_admin_password.txt")
        with remembered.open(base + "/api/me", timeout=15) as response:
            if not json.load(response).get("csrf_token"):
                raise RuntimeError("Remembered login lost across container recreation")
        authenticate(base, replacement)
        authenticate(base, password, rejected=True)
    finally:
        compose("down", "--volumes", "--timeout", "10")


def main():
    """Keep all user configuration and data outside the disposable Compose project."""
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        shutil.copyfile(Path(__file__).resolve().parents[1] / "compose.yaml", root / "compose.yaml")
        check(root, sys.argv[1], 15101, "")
        check(root, sys.argv[1], 15102, secrets.token_urlsafe(24))


if __name__ == "__main__":
    main()
