"""Exercise preflight without the operator database or shell environment."""
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

from app.config import secret_value
from unittest.mock import patch


# Preserve Winsock and the Python user site without inheriting operator settings.
CHILD_ENV = {k: os.environ[k] for k in ("SYSTEMROOT", "APPDATA") if os.name == "nt" and k in os.environ}


class DeploymentTests(unittest.TestCase):
    def check_config(self, **env):
        with tempfile.TemporaryDirectory() as directory:
            result = subprocess.run(
                [sys.executable, "-m", "app.deployment", "check"],
                env={**CHILD_ENV, "PYTHONIOENCODING": "utf-8", "WEB_SCRCPY_DATA_DIR": directory, **env},
                encoding="utf-8", capture_output=True, check=False,
            )
            self.assertEqual(list(Path(directory).iterdir()), [])
            return result

    def test_reject_invalid(self):
        for key, value in (
            ("SESSION_COOKIE_SECURE", "treu"), ("LOG_FILE_ENABLED", "treu"),
            ("SESSION_IDLE_HOURS", "0"), ("REMEMBER_ADMIN_DAYS", "91"),
            ("LOGIN_RATE_LIMIT_MAX", "-1"), ("MAX_SESSIONS_PER_USER", "bad"),
            ("VIDEO_QUEUE_SOFT_LIMIT", "24"), ("PUBLIC_BASE_URL", "https://host:invalid"),
        ):
            with self.subTest(key=key):
                result = self.check_config(**{key: value})
                self.assertEqual(result.returncode, 1)
                self.assertNotIn("treu", result.stderr)

    def test_proxy(self):
        for network in ("*", "0.0.0.0/0", "::/0", "10.1.1.1,broken"):
            self.assertEqual(self.check_config(TRUST_PROXY="true", TRUSTED_PROXY_IPS=network).returncode, 1)
        result = self.check_config(TRUST_PROXY="on", TRUSTED_PROXY_IPS="10.0.0.2,::1",
                                   PUBLIC_BASE_URL="https://example.com")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("SESSION_COOKIE_SECURE ON", result.stdout)

    def test_file_secrets(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "key"
            path.write_text("private-test-value\n", encoding="utf-8")
            with patch.dict(os.environ, {"GEO_LICENSE_KEY_FILE": str(path)}, clear=True):
                self.assertEqual(secret_value("GEO_LICENSE_KEY"), "private-test-value")
            result = self.check_config(GEO_LICENSE_KEY_FILE=str(path), GEO_LICENSE_KEY="private-test-value")
            self.assertEqual(result.returncode, 1)
            self.assertNotIn("private-test-value", result.stderr + result.stdout)

    def test_example(self):
        example = Path(self.enterContext(tempfile.TemporaryDirectory())) / "config.yaml"
        example.write_text("sessions:\n  SESSION_MAX_DAYS: 7\n", encoding="utf-8")
        result = self.check_config(SCRCPYGATE_CONFIG_FILE=str(example), SESSION_MAX_DAYS="5")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("YAML → ENV SESSION_MAX_DAYS", result.stdout)

    def test_session_policy(self):
        with tempfile.TemporaryDirectory() as directory:
            subprocess.run([sys.executable, "-c", """
import secrets
from app import deployment, runtime_settings as rt, storage
deployment.prepare()
storage.init_db()
assert not (storage.DATA_DIR / "initial_admin_password.txt").exists()
assert storage.setup_required()
assert storage.create_first_admin(secrets.token_urlsafe(22))
assert not storage.create_first_admin(secrets.token_urlsafe(22))
assert not storage.setup_required()
storage.upsert_user('viewer', secrets.token_urlsafe(22), 'user')
rt.install({})
first = storage.create_session('admin', remember=True)
assert first['expires_at'] - first['created_at'] == 2 * 86400
regular = storage.create_session('viewer', remember=True)
assert regular['expires_at'] - regular['created_at'] == 9 * 86400
rt.install({'REMEMBER_ENABLED': False, 'MAX_SESSIONS_PER_USER': 1})
session = storage.create_session('admin', remember=True)
assert session['expires_at'] - session['created_at'] == 3 * 3600
assert storage.get_session(first['sid']) is None
assert storage.get_session(regular['sid']) is not None
rt.install({'SESSION_IDLE_HOURS': 72, 'SESSION_MAX_DAYS': 1})
short = storage.create_session('admin')
assert short['expires_at'] - short['created_at'] == 86400
assert storage.renew_session(short['sid'])['expires_at'] == short['absolute_expires_at']
"""], check=True, env={**CHILD_ENV, "WEB_SCRCPY_DATA_DIR": directory, "REMEMBER_ADMIN_DAYS": "2",
                       "REMEMBER_USER_DAYS": "9", "SESSION_IDLE_HOURS": "3"})

    def test_migrated_users_cannot_enroll(self):
        """Only a trusted preset may seed an admin beside imported users."""
        with tempfile.TemporaryDirectory() as directory:
            Path(directory, "users.json").write_text('{"viewer":{"role":"user"}}')
            subprocess.run([sys.executable, "-c", """
import os
from app import storage
storage.init_db()
assert not storage.setup_required()
assert not storage.create_first_admin("untrusted-password")
os.environ["INITIAL_ADMIN_PASSWORD"] = "operator-password"
storage.init_db()
assert storage.authenticate("admin", "operator-password")
assert storage.get_user("viewer")["role"] == "user"
"""], check=True, env={**CHILD_ENV, "WEB_SCRCPY_DATA_DIR": directory})
