"""Offline startup/teardown regressions. Run python -m tools.check_adb_lifecycle."""
import asyncio
import subprocess
import sys
import threading
import unittest
from types import SimpleNamespace
from unittest.mock import patch

import scrcpy
from app.adb_monitor import AdbDeviceMonitor


class AdbStartupTests(unittest.IsolatedAsyncioTestCase):
    async def _run_startup(self, *, slow):
        device = {"id": "usb-test", "enabled": True}
        monitor = AdbDeviceMonitor()
        monitor.codec_probe = False
        monitor.interval = 3
        monitor.rotation_interval = 3
        monitor.startup_probe_timeout = 0.2 if slow else 2
        probe_entered = asyncio.Event()
        iteration_finished = asyncio.Event()
        release = threading.Event()
        if not slow:
            release.set()
        loop = asyncio.get_running_loop()

        def probe(_device_id, _address):
            loop.call_soon_threadsafe(probe_entered.set)
            if not release.wait(5):
                raise RuntimeError("test did not release the probe")
            return {"ok": False, "state": "offline", "detail": "simulated offline USB"}

        async def end_of_iteration():
            iteration_finished.set()

        with patch("app.adb_monitor.storage.list_all_devices", return_value=[device]), \
                patch("app.adb_monitor.storage.get_device", return_value=device), \
                patch.object(monitor, "_probe", side_effect=probe) as probes, \
                patch.object(monitor, "sync_display_rotation", end_of_iteration):
            try:
                startup = asyncio.create_task(monitor.start())
                await asyncio.wait_for(probe_entered.wait(), timeout=3)
                await asyncio.wait_for(startup, timeout=3)
                if slow:
                    self.assertEqual(monitor.snapshot(device["id"])["state"], "checking")
                    # The deadline bounds application startup, not the still-running check.
                    self.assertTrue(monitor._device_locks[device["id"]].locked())
                else:
                    self.assertEqual(monitor.snapshot(device["id"])["state"], "offline")
                release.set()
                await asyncio.wait_for(iteration_finished.wait(), timeout=3)
                self.assertEqual(monitor.snapshot(device["id"])["state"], "offline")
                self.assertEqual(probes.call_count, 1)
            finally:
                release.set()
                await monitor.stop()

    async def test_zero_budget_returns_before_first_probe_completes(self):
        monitor = AdbDeviceMonitor()
        monitor.startup_probe_timeout = 0
        monitor.interval = 3600
        entered, release = asyncio.Event(), asyncio.Event()

        async def scan():
            entered.set()
            await release.wait()

        with patch.object(monitor, "check_all", scan):
            try:
                await asyncio.wait_for(monitor.start(), timeout=2)
                await asyncio.wait_for(entered.wait(), timeout=2)
            finally:
                release.set()
                await monitor.stop()

    async def test_fast_initial_pass_waits_until_next_interval(self):
        await self._run_startup(slow=False)

    async def test_slow_initial_pass_finishes_once_in_background(self):
        await self._run_startup(slow=True)


class ScrcpyServerTests(unittest.TestCase):
    def test_pending_forward_cleanup_does_not_block_or_reuse_port(self):
        old, new = scrcpy.Scrcpy(), scrcpy.Scrcpy()
        old.device_id, new.device_id = "old-usb", "new-usb"
        old.local_port = 45670
        began, release = threading.Event(), threading.Event()
        real_thread = threading.Thread
        cleanup_threads = []
        attempt = 0

        def remove(adb_path, target, port):
            nonlocal attempt
            attempt += 1
            self.assertEqual((adb_path, target, port), (old.adb_path, "old-usb", 45670))
            if attempt == 1:
                return False
            began.set()
            return release.wait(3)

        def new_thread(*args, **kwargs):
            thread = real_thread(*args, **kwargs)
            cleanup_threads.append(thread)
            return thread

        with patch.dict(scrcpy._ORPHAN_FORWARD_PORTS, clear=True), \
                patch.object(scrcpy, "_remove_adb_forward", side_effect=remove), \
                patch.object(scrcpy, "Thread", side_effect=new_thread), \
                patch.object(new, "find_available_port", return_value=45671) as find, \
                patch.object(scrcpy.subprocess, "run", return_value=SimpleNamespace(returncode=0)):
            try:
                self.assertFalse(old.cleanup_adb_forward())
                self.assertIsNone(old.local_port)
                new.setup_adb_forward()
                self.assertEqual(new.local_port, 45671)
                self.assertTrue(began.wait(2))
                self.assertIn(45670, find.call_args.kwargs["excluded_ports"])
                self.assertIn(45670, scrcpy._ORPHAN_FORWARD_PORTS)
                self.assertTrue(old.cleanup_adb_forward())  # stale instance has no mapping to remove
                scrcpy._schedule_orphan_forward_cleanup()    # a second startup cannot claim the same work
                self.assertEqual(len(cleanup_threads), 1)
                self.assertEqual(attempt, 2)
            finally:
                release.set()
                for thread in cleanup_threads:
                    thread.join(timeout=3)
            self.assertNotIn(45670, scrcpy._ORPHAN_FORWARD_PORTS)
            self.assertNotIn(45670, scrcpy._RESERVED_FORWARD_PORTS)
            self.assertFalse(scrcpy._ORPHAN_FORWARD_REAPER.locked())

    def test_blank_server_log_line_is_not_eof(self):
        # Exercise the production reader/wait/exit callback with a real local
        # child instead of adb. Normal diagnostic whitespace precedes an error.
        popen = subprocess.Popen
        source = "print('INFO: ready\\n\\n \\t\\nERROR: encoder stopped')"

        def local_child(_cmd, **kwargs):
            return popen([sys.executable, "-c", source], **kwargs)

        for ready in (False, True):
            with self.subTest(transport_ready=ready):
                server = scrcpy.Scrcpy()
                server.stop = False
                # This direct start_server() test bypasses the socket handshake.
                # Only a published transport notifies its session of an exit.
                server._transport_ready = ready
                server.video_bit_rate, server.max_size, server.max_fps = 1000000, 640, 30
                reasons = []
                server.stream_exit_callback = reasons.append
                with patch("scrcpy.subprocess.Popen", side_effect=local_child):
                    server.start_server()
                self.assertEqual(server.android_process.returncode, 0)
                self.assertTrue(server.android_process.stdout.closed)
                reason = "scrcpy server exited with code 0"
                self.assertEqual(server.unexpected_exit_reason, reason)
                self.assertEqual(reasons, [reason] if ready else [])
                self.assertEqual(server.last_error, "ERROR: encoder stopped")


if __name__ == "__main__":
    unittest.main()
