"""Regression checks for explicit ALAS onboarding."""
import unittest
from unittest.mock import patch

from app import runtime_setup as setup


class SetupTests(unittest.TestCase):
    def test_first_visit_is_read_only(self):
        settings = dict(enabled=False, token_set=False, base_url=setup.DEFAULT)
        with patch.object(setup.alas, "public_settings", return_value=settings), \
                patch.object(setup.storage, "get_setting", return_value="false") as skip, \
                patch.object(setup, "probe") as probe:
            self.assertTrue(setup.initial())
            skip.return_value = "true"
            self.assertFalse(setup.initial())
            skip.return_value = "false"
            settings["token_set"] = True
            self.assertFalse(setup.initial())
            probe.assert_not_called()

    def test_invalid_or_unprotected_runtime_preserves_settings(self):
        with patch.object(setup.storage, "update_settings") as update, \
                patch.object(setup, "probe", side_effect=["unprotected", "auth", "auth"]) as probe:
            for state in ("unprotected", "auth"):
                self.assertEqual(setup.connect(setup.DEFAULT, "bad", replace=True)["state"], state)
            self.assertEqual(probe.call_count, 3)
            update.assert_not_called()
