"""The video hello provides redacted source provenance, independent of client codec/route."""
import unittest
from types import SimpleNamespace
from unittest.mock import patch

from app.mirror_websocket import _video_hello_payload
from app.rtc_bridge import RTCBridge


class SourceProvenanceChecks(unittest.TestCase):
    def test_only_actual_upstream_fallback_is_announced_to_rtc_viewers(self):
        source = SimpleNamespace(video_socket=object(), rtc=None, rtc_fallback_reason="upstream_ice_timeout")
        session = SimpleNamespace(effective_stream_mode="raw", scrcpy=source, running=True,
                                  device_id="fixture-private", snapshot=lambda: {})
        client = SimpleNamespace(id="test", rtc_requested=True)

        def hello():
            return _video_hello_payload(session, client, "dev_public")

        self.assertEqual(hello()["rtc_fallback_reason"], "upstream_ice_timeout")
        self.assertEqual(hello()["video_upstream"], "adb-forward")
        with patch("app.mirror_websocket.rt.webrtc_enabled", return_value=False):
            self.assertNotIn("rtc_fallback_reason", hello())
        session.effective_stream_mode = "legacy"
        self.assertNotIn("rtc_fallback_reason", hello())
        session.effective_stream_mode = "raw"
        client.rtc_requested = False
        self.assertNotIn("rtc_fallback_reason", hello())
        client.rtc_requested = True
        source.rtc_fallback_reason = "private diagnostic message"
        self.assertNotIn("rtc_fallback_reason", hello())
        source.rtc_fallback_reason = "upstream_video"
        source.rtc = RTCBridge([], None, None)
        self.assertNotIn("rtc_fallback_reason", hello())

    def test_source_is_not_inferred_from_browser_protocol(self):
        for running, scrcpy, transport in (
            (True, SimpleNamespace(video_socket=object(), rtc=None), "adb-forward"),
            (True, SimpleNamespace(video_socket=object(), rtc=RTCBridge([], None, None)), "webrtc-helper"),
            (True, SimpleNamespace(video_socket=None, rtc=RTCBridge([], None, None)), None),
            (False, SimpleNamespace(video_socket=object(), rtc=RTCBridge([], None, None)), None),
            (False, None, None),
        ):
            with self.subTest(running=running, transport=transport):
                session = SimpleNamespace(
                    effective_stream_mode="raw",
                    scrcpy=scrcpy,
                    running=running,
                    device_id="fixture-local-device",
                    snapshot=lambda: {},
                )
                client = SimpleNamespace(id="client-a", rtc_requested=False)
                hello = _video_hello_payload(session, client, "dev_public")
                self.assertEqual(hello["video_transport"], "raw-v2")
                self.assertEqual(hello["video_upstream"], transport)
                self.assertNotIn("fixture-local-device", str(hello))
                self.assertNotIn("rtc", hello)


if __name__ == "__main__":
    unittest.main()
