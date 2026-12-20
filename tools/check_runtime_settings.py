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
                patch.object(storage, "get_settings", return_value={rt.key("phone"): json.dumps(device)}), \
                patch.object(rt, "_live", {"max_mbps": 4, "SCRCPY_BITRATE_MODE": "cbr"}):
            resolved = rt.encoder_options("phone")
            self.assertEqual(resolved["max_mbps"], 4)
            self.assertEqual(resolved["SCRCPY_BITRATE_MODE"], "cbr")
            self.assertEqual(resolved["SCRCPY_I_FRAME_INTERVAL"], 2)
            rt._live.clear()
            self.assertEqual(rt.encoder_options("phone")["SCRCPY_BITRATE_MODE"], "vbr")

    def test_webrtc_is_a_device_only_override(self):
        with self.assertRaises(ValueError):
            rt.validate({"webrtc": True})
        with self.assertRaises(ValueError):
            rt.validate({"webrtc": "true"}, device=True)
        settings = {rt.key("phone"): '{"webrtc": true, "max_mbps": 3}'}
        with patch.object(storage, "get_settings", return_value=settings):
            self.assertIs(rt.encoder_options("phone")["webrtc"], True)
            self.assertIsNone(rt.encoder_options("other")["webrtc"])
            self.assertEqual(rt.encoder_options("phone")["max_mbps"], 3)

    def test_new_viewer_uses_admin_default_transport_unless_saved_or_unavailable(self):
        from app.routers.admin_video import _build_video_updates
        from app.services.domain_helpers import user_video_fallback, user_video_options

        settings = dict(storage.DEFAULT_SETTINGS)
        settings.update(_build_video_updates(
            {"enabled_stream_modes": ["raw", "protocol", "legacy"], "scrcpy_stream_mode": "protocol"},
            settings,
        ))
        with patch.object(storage, "get_settings", return_value=settings), \
                patch.object(storage, "get_user_video_preference", return_value=None) as saved:
            self.assertEqual(user_video_fallback("viewer", settings)[0]["scrcpy_stream_mode"], "protocol")
            self.assertEqual(user_video_options("viewer")["scrcpy_stream_mode"], "protocol")
            self.assertEqual(user_video_options("viewer", {"scrcpy_stream_mode": "legacy"})["scrcpy_stream_mode"],
                             "legacy")
            saved.return_value = {"profile": "balanced", "scrcpy_stream_mode": "legacy"}
            self.assertEqual(user_video_options("viewer")["scrcpy_stream_mode"], "legacy")
            saved.return_value = None
            settings["scrcpy_enabled_stream_modes"] = "raw"
            self.assertEqual(user_video_options("viewer")["scrcpy_stream_mode"], "raw")

    def test_network_does_not_rewrite_quality(self):
        from app.routers.admin_video import _build_video_updates
        settings = dict(storage.DEFAULT_SETTINGS, video_preset_balanced_max_fps="48")
        for tier in ("auto", "2mbps", "5mbps", "10mbps", "20mbps", ""):
            updates = _build_video_updates({"bandwidth_preset": tier}, settings)
            self.assertEqual(updates, {
                "video_bandwidth_preset": tier,
                "video_bandwidth_profile": f"h264:{tier}" if tier else "",
            })
            settings.update(updates)
            self.assertFalse(any(k.startswith("video_preset_") for k in _build_video_updates({}, settings)))

    def test_automatic_network_feedback(self):
        from app.auto_rate import AutoRate, Feedback
        from app.mirror_websocket import validate_client_control_payload

        # A zero-ms sample is valid on a coarse local clock.
        sample = Feedback()
        for i, delay in enumerate((0, .24, .24)):
            sample.sent, sample.token = i, str(i)
            sample.ack({"token": str(i)}, i + delay, False)
        self.assertEqual(sample.bad, 2)
        sample.ack({"token": "2"}, 3, False)
        self.assertEqual(sample.bad, 2)
        sample.token = "new"
        sample.ack({"token": "new", "loss": True}, 2.01, True)
        self.assertEqual(sample.bad, 3)
        self.assertFalse(validate_client_control_payload(bytes([125, 0, 1, 2, 3]))[0])

        policy = AutoRate(6_500_000, uplink_mbps=10)
        policy.target = policy.decide(3, False, True, 1)
        self.assertEqual(policy.target, 2_600_000)
        policy.target = policy.decide(3, True, False, 2)
        self.assertEqual(policy.target, 1_800_000)
        self.assertEqual(policy.decide(1, False, True, 5), policy.target)
        self.assertGreater(policy.decide(1, False, True, 8), policy.target)
        for t in range(9, 60):
            policy.target = policy.decide(1, False, True, t)
        self.assertEqual(policy.target, policy.ceiling)

    def test_auto_budget_uses_actual_video(self):
        from app.auto_rate import AutoRate
        rate = AutoRate(6_500_000, uplink_mbps=4.5)
        self.assertFalse(rate.measure(3, 0))
        rate.total_bytes = 750_000  # 2 Mbps per viewer for 3 s
        self.assertTrue(rate.measure(3, 3))
        self.assertFalse(rate.measure(1, 4))
        rate.total_bytes += 750_000
        self.assertFalse(rate.measure(1, 7))
        settings = {"video_bandwidth_profile": "h264:auto", rt.key("phone"): '{"SG_AUTO_UPLINK_MBPS":4.5}'}
        with patch.object(storage, "get_settings", return_value=settings):
            options = rt.encoder_options("phone")
            self.assertTrue(options["auto_rate"])
            self.assertEqual(options["SG_AUTO_UPLINK_MBPS"], 4.5)

    def test_controller_policy_configuration_defaults_precedence_and_next_stream(self):
        from app.auto_rate import AutoRate
        from app import deployment
        key = "SG_AUTO_RATE_POLICY"
        settings = {"video_bandwidth_profile": "h264:auto"}
        with patch.dict(os.environ, {}, clear=True), patch.object(storage, "get_settings", return_value=settings), \
                patch.multiple(rt, _live={}, _inherited={}, _sources={}):
            self.assertEqual(rt.encoder_options("phone")[key], "shared")
            os.environ[key] = "CONTROLLER_FIRST"
            deployment._environment()
            self.assertEqual(rt.encoder_options("phone")[key], "controller_first")
            rt.install({key: "shared"})
            current = AutoRate(3_500_000, policy=rt.encoder_options("phone")[key])
            self.assertEqual(current.policy, "shared")
            settings[rt.key("phone")] = json.dumps({key: "controller_first"})
            self.assertEqual(rt.encoder_options("phone")[key], "controller_first")
            self.assertEqual(current.policy, "shared")  # no mutation of running encoder
            settings["video_bandwidth_profile"] = "h264:5mbps"
            self.assertFalse(rt.encoder_options("phone")["auto_rate"])
            os.environ[key] = "unsupported"
            with self.assertRaisesRegex(ValueError, key):
                deployment._environment()
            with self.assertRaisesRegex(ValueError, key):
                rt.validate({key: "unsupported"}, device=True)

    def test_network_ceiling(self):
        settings = {"video_bandwidth_preset": "2mbps"}
        with patch.object(storage, "get_settings", return_value=settings), patch.object(rt, "_live", {"max_mbps": 6}):
            self.assertEqual(rt.encoder_options("phone")["max_mbps"], 1.3)
            self.assertEqual(rt.encoder_options("phone")["limit_source"], "network")
            settings["video_bandwidth_profile"] = "h264:20mbps"
            self.assertEqual(rt.encoder_options("phone")["max_mbps"], 6)
            settings[rt.key("phone")] = json.dumps({"max_mbps": 1})
            self.assertEqual(rt.encoder_options("phone")["limit_source"], "device")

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
