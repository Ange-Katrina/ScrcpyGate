"""The video hello provides redacted source provenance, independent of client codec/route."""
import unittest
from types import SimpleNamespace

from app.mirror_websocket import _video_hello_payload
from app.rtc_bridge import RTCBridge


class SourceProvenanceChecks(unittest.TestCase):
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
