"""Regression tests for CI source validation, operating on disposable Git worktrees."""

from contextlib import redirect_stdout
import io
from pathlib import Path
import subprocess
import tempfile
import unittest
from unittest.mock import patch

from tools import ci


class SourceValidationTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory(prefix="scrcpygate-ci-")))
        self.enterContext(patch.object(ci, "ROOT", self.root))
        self.git("init", "-q")
        (self.root / "VERSION").write_text("1.2.3\n", encoding="utf-8")

    def git(self, *args):
        subprocess.run(["git", *args], cwd=self.root, check=True, capture_output=True)

    def track(self, name, content):
        path = self.root / name
        path.write_text(content, encoding="utf-8")
        self.git("add", "--", "VERSION", name)
        return path

    def test_checks_regular_files_and_keeps_report_count(self):
        self.track("source.py", "READY = True\n")
        self.track("payload.json", "{}\n")
        self.track("readme.md", "Title\n")
        out = io.StringIO()
        with redirect_stdout(out):
            ci.check_files()
        self.assertIn("Checked 4 tracked files;", out.getvalue())

    def test_missing_non_source_file_fails(self):
        path = self.track("readme.md", "Title\n")
        path.unlink()
        with self.assertRaisesRegex(ValueError, r"Tracked paths missing or not regular files: readme\.md"):
            ci.check_files()

    def test_non_file_replacement_fails(self):
        path = self.track("readme.md", "Title\n")
        path.unlink()
        path.mkdir()
        with self.assertRaisesRegex(ValueError, r"Tracked paths missing or not regular files: readme\.md"):
            ci.check_files()

    def test_checks_version_file_as_regular_source_before_reading_it(self):
        self.track("notes.md", "Notes\n")
        (self.root / "VERSION").unlink()
        with self.assertRaisesRegex(ValueError, "Tracked paths missing or not regular files: VERSION"):
            ci.check_files()
