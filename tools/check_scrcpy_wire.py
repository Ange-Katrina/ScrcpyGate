"""Run from repository root with python -m tools.check_scrcpy_wire."""
import struct
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

import scrcpy
from app.scrcpy_demuxer import ScrcpyProtocolDemuxer


class WireTests(unittest.TestCase):
    def test_framing(self):
        for version, bit in [('3.1', 63), ('5.1', 62)]:
            for raw in (True, False):
                data = b''
                if not raw:
                    data = bytes(1) + b'Q1'.ljust(64, bytes(1)) + b'h264'
                    if version == '5.1':
                        data += struct.pack('>I', 1 << 31)
                    data += struct.pack('>II', 720, 1280)
                for flags in [1 << bit, (1 << (bit - 1)) | 12345, 22222]:
                    data += struct.pack('>QI', flags, 1) + b'x'
                for step in [1, 7, len(data)]:
                    parser = ScrcpyProtocolDemuxer(frames_only=raw, version=version)
                    out = [p for i in range(0, len(data), step) for p in parser.feed(data[i:i+step])]
                    self.assertEqual([(p.config, p.keyframe, p.pts) for p in out],
                                     [(True, False, 0), (False, True, 12345), (False, False, 22222)])
                    if not raw:
                        self.assertEqual(out[-1].width, 720)
                        if version == '5.1':
                            resized = parser.feed(struct.pack('>IIIQI', 0x80000001, 1280, 720, 50, 1) + b'y')
                            self.assertEqual((resized[0].width, resized[0].height), (1280, 720))

    def test_scroll(self):
        data = bytes([3]) + bytes(12) + struct.pack('>hhI', -32768, 16384, 7)
        self.assertEqual(scrcpy._control_wire(data, '3.1'), data)
        self.assertEqual(scrcpy._control_wire(data, '5.1'), data[:13] + struct.pack('>hhI', -2048, 1024, 7))
        touch = bytes([2]) + bytes(31)
        self.assertEqual(scrcpy._control_wire(touch, '5.1'), touch)

    def test_sync_marker_and_rtc_nominal_rate(self):
        root = Path(__file__).resolve().parents[1]
        self.assertTrue(scrcpy._supports_sync_frame(root / "scrcpy-server-auto-5.1"))
        for name in ("scrcpy-server-v5.1", "scrcpy-server-auto-3.1", "missing.jar"):
            self.assertFalse(scrcpy._supports_sync_frame(root / name))
        opts = SimpleNamespace(server_version='5.1', frame_interval=1, bitrate_mode='', low_latency=True,
                               server_log_level='INFO', video_bit_rate=6500000, encoder_name='', stream_mode='raw',
                               max_size=1280, max_fps=24, rtc=SimpleNamespace(scid='00112233', jar='/tmp/test.jar'))
        cmd = scrcpy.Scrcpy._build_server_command(opts)
        self.assertIn('frame-rate=24', cmd)
        self.assertIn('max_fps=24', cmd)
        opts.low_latency = False
        self.assertNotIn('frame-rate=', scrcpy.Scrcpy._build_server_command(opts))

    def test_scoped_gop(self):
        opts = dict(frame_interval=1, bitrate_mode='', low_latency=True, server_log_level='INFO',
                    video_bit_rate=6500000, encoder_name='OMX.rk.video_encoder.avc', stream_mode='raw',
                    max_size=1920, max_fps=30, _adb_target='test-device')

        def command(version='5.1', target='test-device', **overrides):
            with patch.object(scrcpy, 'SCRCPY_SERVER_VERSION', version), \
                    patch.object(scrcpy, 'SCRCPY_RK_SHORT_GOP_TARGET', target):
                return scrcpy.Scrcpy._build_server_command(SimpleNamespace(**(opts | overrides)))

        self.assertIn('i-frame-interval:float=0.5,frame-rate=30,priority=0,latency=1 ', command())
        rtc = SimpleNamespace(scid="00001234", jar="/data/local/tmp/test.jar")
        self.assertIn("max_fps=31", command(rtc=rtc))
        self.assertIn("max_fps=30", command())
        self.assertIn("max_fps=30", command(rtc=rtc, target='other'))
        for args in [dict(target=''), dict(target='*'), dict(_adb_target='other'), dict(version='3.1'),
                     dict(encoder_name=''), dict(encoder_name='another.encoder'), dict(max_fps=1),
                     dict(max_fps=60), dict(stream_mode='protocol'), dict(frame_interval=2)]:
            with self.subTest(args=args):
                self.assertNotIn('frame-rate=', command(**args))
                self.assertNotIn('interval:float', command(**args))

    def test_fixed_rockchip_gop_is_opt_in(self):
        opts = dict(server_version='5.1', frame_interval=1, bitrate_mode='', low_latency=True,
                    server_log_level='INFO', video_bit_rate=6500000, encoder_name='OMX.rk.video_encoder.avc',
                    stream_mode='raw', max_size=1600, max_fps=30, _adb_target='test-device', auto_rate=None,
                    rtc=SimpleNamespace(scid='00112233', jar='/tmp/test.jar'))

        def command(target='test-device', short='', **overrides):
            with patch.object(scrcpy, 'SCRCPY_RK_FIXED_GOP_TARGET', target), \
                    patch.object(scrcpy, 'SCRCPY_RK_SHORT_GOP_TARGET', short):
                return scrcpy.Scrcpy._build_server_command(SimpleNamespace(**(opts | overrides)))

        fixed = command()
        self.assertIn('i-frame-interval:float=1.04,frame-rate=30,', fixed)
        self.assertEqual(fixed.count('i-frame-interval'), 1)
        self.assertIn('max_fps=30', fixed)
        self.assertIn('video_bit_rate=6500000', fixed)
        self.assertIn('i-frame-interval=1,frame-rate=30,', command(target=''))
        self.assertIn('i-frame-interval:float=0.5,', command(short='test-device'))
        for extra in [dict(target=''), dict(target='*'), dict(target='other'), dict(rtc=None),
                      dict(auto_rate=object()), dict(encoder_name=''), dict(encoder_name='other'),
                      dict(frame_interval=2), dict(max_fps=24), dict(low_latency=False),
                      dict(stream_mode='legacy'), dict(server_version='3.1')]:
            with self.subTest(extra=extra):
                self.assertNotIn('i-frame-interval:float=1.04', command(**extra))

    def test_mode_metadata_matches_receiver(self):
        opts = dict(frame_interval=1, bitrate_mode="", low_latency=True, server_log_level="INFO",
                    video_bit_rate=3500000, encoder_name="", max_size=1280, max_fps=30)
        for version in ("3.1", "5.1"):
            for mode in ("protocol", "raw", "legacy"):
                with self.subTest(version=version, mode=mode), patch.object(scrcpy, "SCRCPY_SERVER_VERSION", version):
                    cmd = scrcpy.Scrcpy._build_server_command(SimpleNamespace(**opts, stream_mode=mode))
                    flags = {item.split("=", 1)[0]: item.split("=", 1)[1]
                             for item in cmd.split() if item.startswith("send_")}
                    if mode == "protocol":
                        self.assertEqual(flags, {})
                    else:
                        stream_meta = "send_stream_meta" if version == "5.1" else "send_codec_meta"
                        self.assertEqual(flags, {"send_device_meta": "false", stream_meta: "false",
                                                 "send_frame_meta": "true" if mode == "raw" else "false"})

    def test_command(self):
        opts = SimpleNamespace(frame_interval=1, bitrate_mode='', low_latency=True, server_log_level='INFO',
                               video_bit_rate=3500000, encoder_name='', stream_mode='raw', max_size=1280, max_fps=30)
        cmd = scrcpy.Scrcpy._build_server_command(opts)
        self.assertTrue(Path(scrcpy.SCRCPY_SERVER_PATH).is_file())
        self.assertIn('Server ' + scrcpy.SCRCPY_SERVER_VERSION + ' ', cmd)
        self.assertIn('send_stream_meta=false' if scrcpy.SCRCPY_SERVER_VERSION == '5.1' else 'send_codec_meta=false', cmd)


if __name__ == '__main__':
    unittest.main()
