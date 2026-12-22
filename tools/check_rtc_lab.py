"""Exercise LAN preflight as an operator, with local command fixtures and no daemon."""
import json
import os
from pathlib import Path
import platform
import shutil
import subprocess
import sys
import tempfile
import unittest

from rtc import check_lab


def fake_elf(machine):
    header = bytearray(64)
    header[:6] = b"\x7fELF\x02\x01"
    header[16:18] = (2).to_bytes(2, "little")
    header[18:20] = machine.to_bytes(2, "little")
    return header


MOCK = """from pathlib import Path
import json, sys
p = Path(__file__).parent.parent
name = Path(sys.argv[0]).name
args = sys.argv[1:]
with (p / 'calls').open('a') as log:
    log.write(json.dumps([name, *args]) + '\\n')
if name == 'docker' and args[:2] == ['context', 'inspect']:
    print('unix:///run/docker.sock')
elif name == 'docker' and args[:2] == ['compose', '--project-name'] and args[-3:] == ['config', '--format', 'json']:
    print((p / 'model.json').read_text())
elif name == 'ip' and args == ['-j', '-4', 'addr', 'show', 'up']:
    print('[{"addr_info":[{"local":"192.168.1.20"}]}]')
elif name == 'ss' and args[:3] == ['-H', '-ltn', 'sport = :5001']:
    if (p / 'busy').exists():
        print('LISTEN')
elif name == 'ss' and args[:3] == ['-H', '-lun', 'sport = :5001']:
    if (p / 'udp-busy').exists():
        print('UNCONN')
else:
    print('unapproved test command', file=sys.stderr)
    sys.exit(1)
"""


@unittest.skipUnless(platform.system() == "Linux" and platform.machine().lower() in check_lab.BRIDGE_MACHINES,
                     "LAN preset supports Linux amd64/arm64")
class RtcLanPreflightChecks(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        script = self.root / "rtc" / "check_lab.py"
        script.parent.mkdir()
        shutil.copyfile(check_lab.__file__, script)
        self.argv = [sys.executable, str(script)]
        (self.root / ".env.rtc-lab").touch()
        self.helpers = self.root / "build" / "rtc"
        self.helpers.mkdir(parents=True)
        for name, machine in (("sg-bridge", check_lab.BRIDGE_MACHINES[platform.machine().lower()]),
                              ("sg-android", 183), ("sg-android-amd64", 62)):
            path = self.helpers / name
            path.write_bytes(fake_elf(machine))
            path.chmod(0o755)
        bindir = self.root / "bin"
        bindir.mkdir()
        for name in ("docker", "ip", "ss"):
            path = bindir / name
            path.write_text(f"#!{sys.executable}\n" + MOCK)
            path.chmod(0o700)
        self.env = {"PATH": str(bindir) + os.pathsep + os.defpath, "PYTHONDONTWRITEBYTECODE": "1"}
        self.environment = {
            "ADB_SERVER_SOCKET": check_lab.LAB_ADB_SOCKET, "WEB_SCRCPY_INTERNAL_BIND": "127.0.0.1",
            "WEB_SCRCPY_INTERNAL_PORT": "5001", "SG_RTC_TARGET": "192.168.1.44:5555", "SG_RTC_IPS": "192.168.1.20",
        }
        self.data = {"type": "volume", "source": "rtc-lab-data", "target": "/app/data"}
        self.model = {
            "name": check_lab.PROJECT, "volumes": {"rtc-lab-data": {"name": f"{check_lab.PROJECT}_rtc-lab-data"}},
            "services": {"scrcpygate": {"network_mode": "host", "environment": self.environment, "volumes": [
                self.data, {"type": "bind", "source": str(self.helpers), "target": "/opt/scrcpygate-rtc",
                            "read_only": True},
            ]}},
        }

    def run_check(self, **extra):
        (self.root / "model.json").write_text(json.dumps(self.model))
        return subprocess.run(self.argv, cwd=self.root, env={**self.env, **extra}, check=False,
                              capture_output=True, text=True, timeout=10)

    def assertRejected(self, fragment):
        result = self.run_check()
        self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
        self.assertIn(fragment, result.stderr)

    def test_valid_preflight_reports_what_it_did_not_verify(self):
        result = self.run_check()
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertIn("No device contacted", result.stdout)
        calls = [json.loads(line) for line in (self.root / "calls").read_text().splitlines()]
        self.assertEqual([call[0] for call in calls], ["docker", "docker", "ip", "ss", "ss"])

    def test_rejects_production_credentials(self):
        self.environment["ALAS_TOKEN_ENCRYPTION_KEY"] = "synthetic-only"
        self.assertRejected("deployment credentials")

    def test_wrong_local_address_and_device_address_are_distinguished(self):
        self.environment["SG_RTC_IPS"] = "192.168.1.44"
        self.assertRejected("not the Android device address")
        self.environment["SG_RTC_IPS"] = "192.168.1.99"
        self.assertRejected("not on an active host interface")
        self.environment["SG_RTC_TARGET"] = "android-phone:5555"
        self.assertRejected("literal LAN IPv4")

    def test_rejects_port_in_use_and_wrong_helper(self):
        (self.root / "busy").touch()
        self.assertRejected("already has a listener")
        (self.root / "busy").unlink()
        (self.root / "udp-busy").touch()
        self.assertRejected("gateway UDP port already has a listener")
        (self.root / "udp-busy").unlink()
        (self.helpers / "sg-android").write_bytes(fake_elf(62))
        self.assertRejected("Wrong ELF architecture for sg-android")

    def test_rejects_host_adb_and_production_data_mount(self):
        self.environment["ADB_SERVER_SOCKET"] = "tcp:127.0.0.1:5037"
        self.assertRejected("no longer isolates")
        self.environment["ADB_SERVER_SOCKET"] = check_lab.LAB_ADB_SOCKET
        self.data.update(type="bind", source="/not-read/production")
        self.assertRejected("no longer isolates")

    def test_rejects_remote_docker_before_any_docker_or_network_check(self):
        result = self.run_check(DOCKER_HOST="ssh://lab.example")
        self.assertEqual(result.returncode, 1)
        self.assertIn("not a remote Docker context", result.stderr)
        self.assertFalse((self.root / "calls").exists())


if __name__ == "__main__":
    unittest.main()
