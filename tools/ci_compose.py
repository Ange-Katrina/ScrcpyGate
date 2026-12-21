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

from release_manifest import _release_files


def authenticate(base, password, replacement=None, *, rejected=False, remember=False, forced=None):
    jar = http.cookiejar.CookieJar()
    client = urllib.request.build_opener(
        urllib.request.ProxyHandler({}), urllib.request.HTTPCookieProcessor(jar)
    )

    def request(path, body, token=None):
        headers = {"Content-Type": "application/json", "Origin": base}
        if token:
            headers["X-CSRF-Token"] = token
        req = urllib.request.Request(
            base + path, json.dumps(body).encode(), headers, method="PUT" if token else "POST"
        )
        with client.open(req, timeout=15) as response:
            return json.load(response)

    try:
        session = request("/api/auth/login", {"username": "admin", "password": password, "remember": remember})
    except urllib.error.HTTPError as exc:
        if rejected and exc.code == 401 and json.load(exc).get("code") == "AUTH_INVALID":
            return
        raise
    if rejected or not session.get("csrf_token"):
        raise RuntimeError("Unexpected login result")
    if forced is not None and session["user"]["must_change_password"] is not forced:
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


def check(root, image, mode, port):
    project = "sg-" + secrets.token_hex(6)
    base = f"http://127.0.0.1:{port}"
    data = root.parent / project
    data.mkdir()
    source = mode == "build"
    configured = secrets.token_urlsafe(24) if source else ""
    env = {
        "PATH": os.environ["PATH"], "HOME": os.environ["HOME"],
        "WEB_SCRCPY_BIND": "127.0.0.1", "WEB_SCRCPY_PORT": str(port),
        "SG_RTC_UDP_BIND": "127.0.0.1", "SG_RTC_UDP_PORT": str(port),
        "PUBLIC_BASE_URL": base, "SESSION_COOKIE_SECURE": "false",
        "WEB_SCRCPY_DATA_HOST": str(data),
        "SCRCPYGATE_IMAGE": project + ":local" if source else image,
        "INITIAL_ADMIN_PASSWORD": configured,
    }
    file = "compose.yaml" if mode == "bridge" else f"compose.{mode}.yaml"
    (root / "ci.yaml").write_text(f"services:\n  scrcpygate:\n    container_name: {project}\n")

    def compose(*args, capture=False):
        cmd = ["docker", "compose", "-p", project, "-f", file, "-f", "ci.yaml", *args]
        return subprocess.run(cmd, cwd=root, env=env, check=True, text=True,
                              stdout=subprocess.PIPE if capture else None).stdout

    def inside(code):
        return compose("exec", "-T", "scrcpygate", "python", "-c", code, capture=True).strip()

    def start():
        compose("up", "-d", "--force-recreate", "--no-build", "--pull", "never",
                "--wait", "--wait-timeout", "120")

    def owner(user):
        subprocess.run(["docker", "run", "--rm", "--user", "0", "-v", f"{data}:/data",
                        image, "chown", "-R", user, "/data"], check=True)

    probe = "from pathlib import Path; p=Path('/app/data/initial_admin_password.txt'); "
    print(f"Checking {file}: fresh data", flush=True)
    try:
        if mode == "bridge":
            candidate = env.pop("SCRCPYGATE_IMAGE")
            defaults = json.loads(compose("config", "--format", "json", capture=True))
            service = defaults["services"]["scrcpygate"]
            if service["image"] != "ghcr.io/ange-katrina/scrcpygate:dev" or "build" in service:
                raise RuntimeError("Default deployment must use the prebuilt dev image")
            env["SCRCPYGATE_IMAGE"] = candidate
        if source:
            compose("build")
        owner("app:app")
        start()
        if configured:
            inside(probe + "assert not p.exists()")
            password = configured
        else:
            password = inside(probe + "assert p.stat().st_mode & 0o777 == 0o600; print(p.read_text())")
            if not password:
                raise RuntimeError("Empty recovery file")
            inside("from app import storage; assert not storage.init_db()")
        print(f"Checking {file}: recreate before login", flush=True)
        env["INITIAL_ADMIN_PASSWORD"] = secrets.token_urlsafe(24)
        start()
        if not configured and password != inside(probe + "print(p.read_text())"):
            raise RuntimeError("Recovery file changed across recreation")
        if mode == "host":
            authenticate(base, password)
            inside(probe + "import os; os.utime(p, (1, 1)); from app import storage; "
                   "storage.run_storage_maintenance(); assert not p.exists()")
            authenticate(base, password)
            password = compose("exec", "-T", "-e", "SCRCPYGATE_SHOW_GENERATED_PASSWORD=true",
                               "scrcpygate", "python", "-m", "app.cli", "reset-admin",
                               capture=True).strip()
            inside(probe + "assert not p.exists()")
        replacement = secrets.token_urlsafe(24)
        authenticate(base, password, replacement, forced=not configured)
        inside(probe + "assert not p.exists()")
        remembered = authenticate(base, replacement, remember=True, forced=False)
        print(f"Checking {file}: recreate after password change", flush=True)
        start()
        inside(probe + "assert not p.exists()")
        with remembered.open(base + "/api/me", timeout=15) as response:
            if not json.load(response).get("csrf_token"):
                raise RuntimeError("Remembered login lost across container recreation")
        authenticate(base, replacement)
        authenticate(base, password, rejected=True)
    finally:
        try:
            compose("down", "--timeout", "10")
        finally:
            owner(f"{os.getuid()}:{os.getgid()}")


def main():
    if os.environ.get("GITHUB_ACTIONS") != "true":
        raise SystemExit("Run only on disposable GitHub Actions runners")
    repo = Path(__file__).resolve().parents[1]
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp) / "source"
        for path in _release_files(repo):
            target = root / path.relative_to(repo)
            target.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(path, target)
        for i, mode in enumerate(("bridge", "host", "build")):
            check(root, sys.argv[1], mode, 15101 + i)


if __name__ == "__main__":
    main()
