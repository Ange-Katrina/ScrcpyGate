"""Regression checks for ALAS native page frame filtering."""
import unittest
from dataclasses import replace

from app.alas_embed_policy import ProxyDecision
from app.alas_embed_transport import _unused_readonly_pin
from app.alas_policy_json import text_has_marker, text_has_word_marker


class NativeFrameChecks(unittest.TestCase):
    def test_only_skip_readonly_pin_registrations(self):
        readonly = ProxyDecision(allowed=True, filtered=True, can_edit=False, can_run=True)
        spec = dict(name="Campaign_Name", callback_id="onchange-1", clear=False)
        frame = dict(command="pin_onchange", task_id="index", spec=spec)
        self.assertTrue(_unused_readonly_pin(frame, readonly))
        self.assertFalse(_unused_readonly_pin(frame, replace(readonly, can_edit=True)))
        self.assertFalse(_unused_readonly_pin(frame, replace(readonly, filtered=False)))
        for payload in (
            None, [frame], dict(frame, command="pin_value"), dict(frame, command="run_script"),
            dict(frame, spec=dict(spec, callback_id=None, clear=True)),
            dict(frame, spec=dict(spec, value=123)), dict(frame, extra=True),
        ):
            with self.subTest(payload=payload):
                self.assertFalse(_unused_readonly_pin(payload, readonly))

    def test_management_and_action_boundaries(self):
        markers = ("manage", "alas.config_list", "check_update", "管理员")
        for name in ("Manage", "ALASConfigList", "checkUpdate", "check-update", "管理员工具"):
            self.assertTrue(text_has_word_marker(name, markers))
        self.assertFalse(text_has_word_marker("GameManager", markers))
        self.assertTrue(text_has_marker("ALAS_RUN-执行", ("run",)))
        self.assertFalse(text_has_marker("running", ("run",)))
