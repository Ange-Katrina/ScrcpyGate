"""Smoke-test the real Uvicorn application on an ephemeral loopback port."""

from __future__ import annotations

import asyncio
import json
import os
from pathlib import Path
import secrets
import socket
import subprocess
import sys
import tempfile
import time
import unittest

import httpx
import websockets


REPO = Path(__file__).resolve().parents[1]
# Prebind the TCP socket in the child so choosing an ephemeral port cannot
# race with another test. All HTTP and WebSocket handlers are production code.
SERVE = """
import os
from pathlib import Path
import signal
import socket
import sys

import uvicorn

# Uvicorn first handles SIGTERM and completes ASGI shutdown, then delivers
# it to the previous handler. Keep this test process alive long enough to
# flush its asynchronous logs and observe that shutdown completed.
signal.signal(signal.SIGTERM, lambda *_: None)

with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as listener:
    listener.bind(("127.0.0.1", 0))
    port = listener.getsockname()[1]
    os.environ["WEB_SCRCPY_INTERNAL_BIND"] = "127.0.0.1"
    os.environ["WEB_SCRCPY_INTERNAL_PORT"] = str(port)
    os.environ["PUBLIC_BASE_URL"] = f"http://127.0.0.1:{port}"
    Path(sys.argv[1]).write_text(str(port), encoding="ascii")
    uvicorn.Server(uvicorn.Config("app.main:app", log_level="info")).run(sockets=[listener])
"""


def ready(process, portfile):
    until = time.monotonic() + 15
    with httpx.Client(timeout=0.5, trust_env=False) as client:
        while time.monotonic() < until:
            if process.poll() is not None:
                raise RuntimeError("Uvicorn exited before health check")
            try:
                port = int(portfile.read_text(encoding="ascii"))
                base = f"http://127.0.0.1:{port}"
                response = client.get(base + "/healthz")
                if response.status_code == 200 and response.json() == {"ok": True}:
                    return port, base
            except (OSError, ValueError, httpx.HTTPError):
                pass
            time.sleep(0.05)
    raise RuntimeError("Uvicorn did not become ready")


class NativeSmoke(unittest.TestCase):
    @unittest.skipUnless(os.name == "posix", "requires POSIX process signals")
    def test_health_login_events_and_shutdown(self):
        with tempfile.TemporaryDirectory(prefix="scrcpygate-native-") as temp:
            folder = Path(temp)
            log_path, portfile = folder / "server.log", folder / "port"
            password = secrets.token_urlsafe(32)
            env = {
                "PATH": os.environ.get("PATH", os.defpath),
                "HOME": temp,
                "WEB_SCRCPY_DATA_DIR": str(folder / "data"),
                "ADB_PATH": "/bin/false",
                "ADB_AUTOCONNECT": "false",
                "GEO_UPDATE_ENABLED": "false",
                "GEO_MODE": "off",
                "SESSION_COOKIE_SECURE": "false",
                "PYTHONDONTWRITEBYTECODE": "1",
                "NO_PROXY": "127.0.0.1,localhost",
            }
            with log_path.open("wb") as log:
                proc = subprocess.Popen([sys.executable, "-c", SERVE, str(portfile)],
                                        cwd=REPO, env=env, stdout=log, stderr=subprocess.STDOUT)
                try:
                    port, base = ready(proc, portfile)
                    health_env = {**env, "WEB_SCRCPY_INTERNAL_BIND": "127.0.0.1",
                                  "WEB_SCRCPY_INTERNAL_PORT": str(port)}
                    subprocess.run([sys.executable, "-m", "app.container_health"], cwd=REPO,
                                   env=health_env, check=True, timeout=8)
                    with httpx.Client(base_url=base, headers={"Origin": base}, trust_env=False,
                                      timeout=5) as client:
                        status = "/api/auth/challenge?status=1"
                        self.assertTrue(client.get(status).json()["setup_required"])
                        credentials = {"username": "admin", "password": password, "confirm_password": password}
                        self.assertEqual(client.post("/api/auth/login", json={**credentials, "confirm_password": "wrong"}).status_code, 400)
                        login = client.post("/api/auth/login", json=credentials)
                        login.raise_for_status()
                        self.assertFalse(client.get(status).json()["setup_required"])
                        self.assertFalse(login.json()["user"]["must_change_password"])
                        self.assertEqual(client.post("/api/auth/login", json=credentials).status_code, 409)
                        self.assertFalse((folder / "data" / "initial_admin_password.txt").exists())
                        user = client.get("/api/me")
                        user.raise_for_status()
                        self.assertEqual(user.json()["user"]["username"], "admin")
                        self.assertEqual(client.get("/api/devices").json()["devices"], [])
                        cookie = "; ".join(f"{k}={v}" for k, v in client.cookies.items())
                        asyncio.run(self.check_events(base, cookie))
                        logout = client.post("/api/auth/logout", headers={"X-CSRF-Token": user.json()["csrf_token"]})
                        self.assertEqual(logout.json(), {"ok": True})
                        self.assertEqual(client.get("/api/me").status_code, 401)
                finally:
                    if proc.poll() is None:
                        proc.terminate()
                        try:
                            proc.wait(timeout=10)
                        except subprocess.TimeoutExpired:
                            proc.kill()
                            proc.wait(timeout=5)
                            raise
            self.assertEqual(proc.returncode, 0)
            self.assertIn("APP_SHUTDOWN", log_path.read_text(encoding="utf-8"))
            with socket.socket() as listener:
                listener.settimeout(0.5)
                self.assertNotEqual(listener.connect_ex(("127.0.0.1", port)), 0)

    async def check_events(self, base, cookie):
        async with websockets.connect("ws" + base[4:] + "/ws/events", origin=base,
                                      extra_headers={"Cookie": cookie}, open_timeout=5,
                                      close_timeout=2) as connection:
            hello = json.loads(await asyncio.wait_for(connection.recv(), timeout=5))
            self.assertEqual((hello["type"], hello["username"]), ("hello", "admin"))


if __name__ == "__main__":
    unittest.main()
