"""Offline regression checks. Run python -m tools.check_runtime_settings."""
import json
import os
import tempfile
from pathlib import Path
import unittest
from unittest.mock import AsyncMock, patch

from fastapi import HTTPException

from app import runtime_settings as rt, storage
from app.adb_monitor import AdbDeviceMonitor
from app.mirror_runtime import ClientSession


class RuntimeSettingsTests(unittest.TestCase):
    def test_runtime_pages_cover_every_global_field_once(self):
        remaining = set(rt.FIELDS)
        for area, groups in {
            "quality": {"encoder", "transport", "adb"}, "security": {"sessions"},
            "site": {"login"}, "logs": {"logs"},
        }.items():
            fields = rt.page_fields(area)
            self.assertLessEqual(fields, remaining)
            self.assertEqual({rt.FIELDS[k][0] for k in fields}, groups)
            remaining -= fields
        self.assertFalse(remaining)
        device = rt.page_fields("quality", device=True)
        self.assertEqual(device, {k for k, spec in rt.FIELDS.items() if spec[0] == "encoder"} | {"webrtc"})
        for area in ("security", "site", "logs", "unknown"):
            with self.assertRaises(ValueError):
                rt.page_fields(area, device=True)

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

    def test_gateway_defaults_and_global_overrides(self):
        from app import deployment

        with tempfile.TemporaryDirectory() as directory, patch.dict(os.environ, {}, clear=True), \
                patch.multiple(rt, _live={}, _sources={}, _inherited={}, shadowed=[]):
            self.assertEqual(rt.rtc_addresses(), {'lan': '', 'public': '', 'public_port': 5001})
            self.assertEqual(rt.describe('{}', '', area='quality')['rtc_udp_port'], 5001)
            with patch.dict(os.environ, SG_RTC_UDP_PORT='5123'):
                self.assertEqual(rt.rtc_addresses()['public_port'], 5123)
                fields = rt.describe('{}', '', area='quality')['fields']
                self.assertEqual(next(f['default'] for f in fields if f['name'] == 'SG_RTC_PUBLIC_PORT'), 5123)
                with patch.dict(os.environ, SG_RTC_PUBLIC_PORT='55001'):
                    self.assertEqual(rt.rtc_addresses()['public_port'], 55001)
            path = Path(directory) / 'test.yaml'
            path.write_text('transport: {SG_RTC_PUBLIC_HOST: rtc.example.com, SG_RTC_PUBLIC_PORT: 55001}',
                            encoding='utf-8')
            os.environ.update(SCRCPYGATE_CONFIG_FILE=str(path), SG_RTC_LAN_IP='192.168.1.2', SG_RTC_UDP_PORT='5123')
            deployment._environment()
            rt.load_defaults()
            self.assertEqual(rt.rtc_addresses(), {'lan': '192.168.1.2', 'public': 'rtc.example.com', 'public_port': 55001})
            overrides = {'SG_RTC_PUBLIC_HOST': '203.0.113.2', 'SG_RTC_PUBLIC_PORT': 5001, 'SG_RTC_LAN_IP': ''}
            rt.install_saved(json.dumps(overrides))
            self.assertEqual(rt.rtc_addresses(), {'lan': '', 'public': '203.0.113.2', 'public_port': 5001})
            self.assertEqual(rt.describe('{}', '', area='quality')['rtc_udp_port'], 5123)
            for name, value in overrides.items():
                with self.subTest(name=name), self.assertRaises(ValueError):
                    rt.validate({name: value}, device=True)

    def test_gateway_address_and_port_validation(self):
        from app import deployment

        for name, invalid in {
            'SG_RTC_LAN_IP': ['rtc.example.com', '127.0.0.1', '169.254.0.1', '10.2.3.256'],
            'SG_RTC_PUBLIC_HOST': ['https://rtc.example.com', 'not.a:5001', 'bad..host', 'a/b.com', '::1',
                                   '256.0.0.1', '0.0.0.0', '224.0.0.2', '0.2.3.4', '-bad.example'],
            'SG_RTC_PUBLIC_PORT': [0, 65536, '5001', True],
            'SG_RTC_UDP_PORT': [5001],  # Deployment only.
        }.items():
            for value in invalid:
                with self.subTest(name=name, value=value), self.assertRaises(ValueError):
                    rt.validate({name: value})
        for name, value in [('SG_RTC_UDP_PORT', '0'), ('SG_RTC_UDP_PORT', '5001/udp'),
                            ('SG_RTC_PUBLIC_PORT', '65536'), ('SG_RTC_PUBLIC_HOST', 'bad/example')]:
            with patch.dict(os.environ, {name: value}, clear=True), self.assertRaisesRegex(ValueError, name):
                deployment._environment()

    def test_global_transport_fields_are_typed_and_inherit_deployment_defaults(self):
        valid = {"SG_RTC_ENABLED": False, "SCRCPY_SERVER_VERSION": "5.1"}
        self.assertEqual(rt.validate(valid), valid)
        for key, value in valid.items():
            with self.subTest(key=key), self.assertRaises(ValueError):
                rt.validate({key: value}, device=True)
        for invalid in ({"SG_RTC_ENABLED": "false"}, {"SG_RTC_ENABLED": 1},
                        {"SCRCPY_SERVER_VERSION": 5.1}, {"SCRCPY_SERVER_VERSION": "latest"}):
            with self.subTest(invalid=invalid), self.assertRaises(ValueError):
                rt.validate(invalid)
        with tempfile.TemporaryDirectory() as directory, patch.dict(os.environ, {}, clear=True), \
                patch.multiple(rt, _live={}, _sources={}, _inherited={}, shadowed=[]):
            path = Path(directory) / "test.yaml"
            path.write_text('transport: {SG_RTC_ENABLED: false, SCRCPY_SERVER_VERSION: "5.1"}', encoding="utf-8")
            os.environ["SCRCPYGATE_CONFIG_FILE"] = str(path)
            rt.load_defaults()
            rt.install({})
            self.assertFalse(rt.webrtc_enabled())
            self.assertEqual(rt.get("SCRCPY_SERVER_VERSION", "3.1"), "5.1")
            os.environ.update(SG_RTC_ENABLED="true", SCRCPY_SERVER_VERSION="3.1")
            rt.load_defaults()
            rt.install_saved(json.dumps(valid))
            self.assertFalse(rt.webrtc_enabled())
            self.assertEqual(rt.get("SCRCPY_SERVER_VERSION", "3.1"), "5.1")
            rt.install({})
            self.assertTrue(rt.webrtc_enabled())
            fields = {f["name"]: f for f in rt.describe("", "", area="quality")["fields"]}
            self.assertEqual(fields["SCRCPY_SERVER_VERSION"]["default"], "3.1")
            self.assertEqual(fields["SG_RTC_ENABLED"]["source"], "env")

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


class RuntimePageSaveTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        from app import storage_core
        from app.routers import admin_video

        self.routes = admin_video
        root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.enterContext(patch.multiple(storage_core, DATA_DIR=root, DB_PATH=root / "test.db"))
        self.enterContext(patch.multiple(rt, _live={}, _sources={}, _inherited={}))
        self.enterContext(patch.object(storage, "list_all_devices", return_value=[]))
        self.enterContext(patch.object(admin_video.security, "require_admin"))
        self.enterContext(patch.object(admin_video.security, "verify_csrf"))
        self.audit = self.enterContext(patch.object(admin_video, "audit_request"))
        self.reload_logs = self.enterContext(patch("app.logging_config.setup_logging"))
        with storage.db_connect() as conn:
            conn.execute("CREATE TABLE settings(key TEXT PRIMARY KEY, value TEXT)")
            conn.execute("CREATE TABLE devices(id TEXT PRIMARY KEY, address TEXT)")
            conn.execute("INSERT INTO devices VALUES ('A', 'a'), ('B', 'b')")
            conn.commit()

    async def save(self, area, version, values, device_id=""):
        body = {"values": values, "revision": version}
        with patch.object(self.routes, "parse_body", AsyncMock(return_value=body)):
            return await self.routes.save_runtime_config(None, area=area, device_id=device_id)

    async def test_empty_device_draft_cannot_overwrite_another_scope(self):
        version = rt.describe("", "A", area="quality")["revision"]
        for target in ("", "B"):
            with self.subTest(target=target), self.assertRaises(HTTPException) as caught:
                await self.save("quality", version, {"max_mbps": 5}, target)
            self.assertEqual(caught.exception.status_code, 409)
        self.audit.assert_not_called()
        result = await self.save("quality", version, {"max_mbps": 5}, "A")
        self.assertEqual(result["values"], {"max_mbps": 5})
        self.assertFalse(rt._live)

    async def test_different_pages_merge_and_inherit_without_resetting_others(self):
        legacy = await self.routes.runtime_config(None)
        self.assertNotIn("area", legacy)
        old = {"site_title": "Original", "max_mbps": 6.5, "SESSION_IDLE_HOURS": 12}
        full = await self.save("", legacy["revision"], old)
        self.assertEqual(full["values"], old)
        site = await self.routes.runtime_config(None, area="site")
        logs = await self.routes.runtime_config(None, area="logs")
        self.assertEqual(site["values"], {"site_title": "Original"})
        self.assertNotIn("devices", site)
        self.assertTrue(site["diagnostics"])
        self.assertFalse(logs["diagnostics"])
        result = await self.save("logs", logs["revision"], {"LOG_BACKUP_COUNT": 8})
        self.assertEqual(result["values"], {"LOG_BACKUP_COUNT": 8})
        self.reload_logs.assert_called_once()
        self.assertEqual(self.audit.call_args.kwargs["metadata"]["fields"], ["LOG_BACKUP_COUNT"])
        await self.save("site", site["revision"], {"show_version": False})
        self.reload_logs.assert_called_once()
        expected = {"max_mbps": 6.5, "SESSION_IDLE_HOURS": 12, "LOG_BACKUP_COUNT": 8, "show_version": False}
        self.assertEqual(json.loads(storage.get_setting(rt.KEY)), expected)
        self.assertEqual(rt._live, expected)
        self.assertEqual(self.audit.call_args.kwargs["metadata"]["fields"], ["show_version", "site_title"])
        self.assertEqual(self.audit.call_args.kwargs["target_type"], "system_settings")

    async def test_master_switch_preserves_per_device_preferences_and_target(self):
        from app.rtc_bridge import RTCBridge

        with patch.dict(os.environ, SG_RTC_TARGET="a", SCRCPY_SERVER_VERSION="3.1",
                        SG_RTC_BRIDGE=__file__, SG_RTC_AGENT=__file__):
            info = await self.routes.runtime_config(None, area="quality")
            self.assertTrue(info["rtc_helpers_available"])
            off = await self.save("quality", info["revision"], {"SG_RTC_ENABLED": False, "SCRCPY_SERVER_VERSION": "5.1"})
            device = rt.describe("", "A", "a", area="quality")
            saved = await self.save("quality", device["revision"], {"webrtc": True}, "A")
            self.assertFalse(saved["fields"][0]["global_enabled"])
            self.assertFalse(RTCBridge.configured("a", True))
            with self.assertRaises(HTTPException) as caught:
                await self.save("quality", rt.describe("", "B", "b", area="quality")["revision"], {"webrtc": True}, "B")
            self.assertEqual(caught.exception.status_code, 422)
            await self.save("quality", off["revision"], {"SG_RTC_ENABLED": True, "SCRCPY_SERVER_VERSION": "5.1"})
            self.assertEqual(json.loads(storage.get_setting(rt.key("A"))), {"webrtc": True})
            self.assertTrue(RTCBridge.configured("a", rt.encoder_options("A")["webrtc"]))
            self.assertFalse(RTCBridge.configured("a"))  # Changing the classic version does not opt in a device.
            self.assertFalse(RTCBridge.configured("b", True))

    async def test_reject_stale_or_misdirected_saves(self):
        version = (await self.routes.runtime_config(None, area="site"))["revision"]
        await self.save("site", version, {"site_title": "Current"})
        for area, values, status in [("site", {"site_title": "Stale"}, 409), ("", {}, 409),
                                     ("logs", {}, 409), ("unknown", {}, 422),
                                     ("site", {"LOG_BACKUP_COUNT": 8}, 422)]:
            with self.subTest(area=area), self.assertRaises(HTTPException) as caught:
                await self.save(area, version, values)
            self.assertEqual(caught.exception.status_code, status)
        self.assertEqual(json.loads(storage.get_setting(rt.KEY)), {"site_title": "Current"})
        self.audit.assert_called_once()


if __name__ == "__main__":
    unittest.main()
