"""Offline regression checks. Run python -m tools.check_runtime_settings."""
import json
import os
import tempfile
from pathlib import Path
import unittest
from unittest.mock import patch

from app import runtime_settings as rt, storage
from app.adb_monitor import AdbDeviceMonitor
from app.mirror_runtime import ClientSession


class RuntimeSettingsTests(unittest.TestCase):
    def test_yaml_inheritance(self):
        example = Path(__file__).resolve().parents[1] / "config.example.yaml"
        with patch.dict(os.environ, {"SCRCPYGATE_CONFIG_FILE": str(example),
                                    "ADB_HEARTBEAT_INTERVAL": "25",
                                    "SCRCPYGATE_COMPOSE_DEFAULTS": "true"}, clear=True), \
                patch.multiple(rt, _live={}, _sources={}, _inherited={}):
            rt.load_defaults()
            fields = {f["name"]: f for f in rt.describe("", "")["fields"]}
            self.assertEqual(fields["LOG_LEVEL"]["source"], "yaml")
            self.assertEqual(fields["ADB_HEARTBEAT_INTERVAL"]["default"], 25)
            self.assertEqual(fields["ADB_HEARTBEAT_INTERVAL"]["source"], "env")
            with self.assertRaises(ValueError):
                rt.install_saved('{"VIDEO_QUEUE_SOFT_LIMIT": 25, "max_mbps": 5}')
            rt.install_saved('{"max_mbps": 5}')
            self.assertEqual(rt.get("max_mbps", 1), 5)
            rt.install({})
            self.assertEqual(rt.get("max_mbps", 1), 10)
            del os.environ["SCRCPYGATE_CONFIG_FILE"]
            rt.load_defaults()
            self.assertEqual(rt._inherited, rt.COMPOSE_DEFAULTS)
            del os.environ["SCRCPYGATE_COMPOSE_DEFAULTS"]
            rt.load_defaults()
            self.assertEqual(rt._inherited, {})

    def test_yaml_rejected(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "config.yaml"
            with patch.dict(os.environ, {"SCRCPYGATE_CONFIG_FILE": str(path)}, clear=True):
                with self.assertRaises(FileNotFoundError):
                    rt.load_defaults()
                for bad in ("logs: {LOG_LEVEL: INVALID}", "encoder: {max_mbps: 12}",
                            "adb: {LOG_LEVEL: DEBUG}", "logs: {INITIAL_ADMIN_PASSWORD: secret}",
                            "logs: {}\nlogs: {}", "logs: {LOG_LEVEL: INFO, LOG_LEVEL: DEBUG}",
                            "adb: {ADB_AUTOCONNECT: 'false'}", "encoder: &a {}\nadb: *a",
                            "transport: {VIDEO_QUEUE_MAXSIZE: 10, VIDEO_QUEUE_SOFT_LIMIT: 10}",
                            "[]", "logs: [", "#" * 65537):
                    path.write_text(bad, encoding="utf-8")
                    with self.subTest(bad=bad[:80]), self.assertRaises(ValueError):
                        rt.load_defaults()

    def test_input_boundaries(self):
        for values in ({"ADB_PATH": "/tmp"}, {"ADB_AUTOCONNECT": "false"}, {"max_mbps": True},
                       {"max_mbps": float("nan")}, {"max_mbps": 11}, {"SCRCPY_BITRATE_MODE": "unknown"},
                       {"VIDEO_QUEUE_MAXSIZE": 16, "VIDEO_QUEUE_SOFT_LIMIT": 16}):
            with self.subTest(values=values), self.assertRaises(ValueError):
                rt.validate(values)
        with self.assertRaises(ValueError):
            rt.validate({"LOG_LEVEL": "DEBUG"}, device=True)
        self.assertEqual(rt.decode("broken"), {})

    def test_device_inheritance(self):
        device = {"max_mbps": 7, "SCRCPY_I_FRAME_INTERVAL": 2}
        with patch.dict(os.environ, SCRCPY_BITRATE_MODE="vbr"), \
                patch.object(storage, "get_setting", return_value=json.dumps(device)), \
                patch.object(rt, "_live", {"max_mbps": 4, "SCRCPY_BITRATE_MODE": "cbr"}):
            resolved = rt.encoder_options("phone")
            self.assertEqual(resolved["max_mbps"], 4)
            self.assertEqual(resolved["SCRCPY_BITRATE_MODE"], "cbr")
            self.assertEqual(resolved["SCRCPY_I_FRAME_INTERVAL"], 2)
            rt._live.clear()
            self.assertEqual(rt.encoder_options("phone")["SCRCPY_BITRATE_MODE"], "vbr")

    def test_queue_snapshot(self):
        with patch.object(rt, "_live", {"VIDEO_QUEUE_MAXSIZE": 22, "VIDEO_QUEUE_SOFT_LIMIT": 7}):
            first = ClientSession("a", "tester", None)
            rt._live.update(VIDEO_QUEUE_MAXSIZE=11, VIDEO_QUEUE_SOFT_LIMIT=0)
            second = ClientSession("b", "tester", None)
            self.assertEqual((first.queue.maxsize, first.soft_limit()), (22, 7))
            self.assertEqual((second.queue.maxsize, second.soft_limit()), (11, 11))

    def test_adb_refresh(self):
        with patch.object(rt, "_live", {"ADB_HEARTBEAT_INTERVAL": 25}):
            monitor = AdbDeviceMonitor()
            self.assertEqual(monitor.interval, 25)
            rt._live.update(ADB_HEARTBEAT_INTERVAL=8, SCRCPY_CODEC_PROBE=False)
            monitor.refresh_settings()
            self.assertEqual(monitor.interval, 8)
            self.assertFalse(monitor.codec_probe)


if __name__ == "__main__":
    unittest.main()
