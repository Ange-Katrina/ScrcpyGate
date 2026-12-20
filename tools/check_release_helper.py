"""Exercise the manual release CLI with a stateful Docker double. No daemon or network."""
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest


ROOT = Path(__file__).resolve().parents[1]
OLD, NEW = "sha256:" + "1" * 64, "sha256:" + "2" * 64
CURRENT_REF = "example.test/sg:dev"
DIGEST = "example.test/sg@sha256:" + "a" * 64


# Handles both the old and current CLI command shapes, so the same fixture can
# demonstrate deployment/reporting regressions on the release baseline.
FAKE = """import json, os, sys
from pathlib import Path
p = Path(os.environ["STATE"])
st = json.loads(p.read_text())
cmd, args = Path(sys.argv[0]).name, sys.argv[1:]
sc = os.environ.get("SCENARIO", "")
st["calls"].append([cmd, *args])
ret = 0
if cmd == "curl":
    print("200")  # A healthy HTTP listener is not evidence of the running image.
elif args and args[0] == "compose":
    if "ps" in args:
        print("abc123")
    elif "up" in args:
        envfile = (p.parent / ".env").read_text().splitlines()
        ref = os.environ.get("SCRCPYGATE_IMAGE") or next(v.split("=", 1)[1] for v in reversed(envfile) if v.startswith("SCRCPYGATE_IMAGE="))
        n = st["refs"].get(ref, "")
        if not n: ret = 1
        elif sc == "rollback_fails" and ref.startswith("scrcpygate:rollback-"): ret = 1
        elif sc in ("wrong_candidate", "rollback_fails") and n == st["new"]: pass
        else: st["actual"] = n
    else: ret = 1
elif args and args[0] == "inspect":
    fmt = args[args.index("--format")+1]
    if "{{.Config.Image}}" in fmt: print(st["old_ref"])
    elif "{{.Image}}" in fmt: print(st["actual"])
    elif ".State.Health" in fmt: print("dead" if sc == "bad_candidate" and st["actual"] == st["new"] else "healthy")
    else: ret = 1
elif args[:2] == ["image", "inspect"]:
    ref = args[-1]
    if ref in st["refs"]:
        if "--format" in args: print(st["refs"][ref])
    else: ret = 1
elif args[:2] == ["image", "tag"]:
    st["refs"][args[3]] = args[2]
elif args and args[0] == "pull":
    if sc == "pull_fails": ret = 1
    else: st["refs"][args[1]] = st["new"]
else: ret = 1
p.write_text(json.dumps(st))
sys.exit(ret)
"""


@unittest.skipUnless(shutil.which("sh") and os.name == "posix", "POSIX deployment CLI")
class ReleaseHelperTests(unittest.TestCase):
    def setUp(self):
        self.dir = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.state = self.dir / "state.json"
        self.state.write_text(json.dumps({"actual": OLD, "old_ref": CURRENT_REF, "new": NEW,
                                         "refs": {CURRENT_REF: OLD, DIGEST: NEW}, "calls": []}))
        self.dotenv = self.dir / ".env"
        self.original = f"KEEP=unchanged\nSCRCPYGATE_IMAGE={CURRENT_REF}\n"
        self.dotenv.write_text(self.original)
        self.dotenv.chmod(0o600)
        (self.dir / "compose.yaml").write_text("services:\n  app:\n    image: ${SCRCPYGATE_IMAGE}\n")
        bindir = self.dir / "bin"
        bindir.mkdir()
        for name in ("docker", "curl"):
            tool = bindir / name
            tool.write_text(f"#!{sys.executable}\n" + FAKE)
            tool.chmod(0o700)
        self.env = {"PATH": str(bindir) + os.pathsep + os.defpath, "STATE": str(self.state)}

    def release(self, ref=DIGEST, *extra, **env):
        return subprocess.run(["sh", str(ROOT / "tools/deploy_release.sh"), "--compose-dir", str(self.dir),
                               "--project", "custom-project", "--service", "app", "--timeout", "5",
                               "--image", ref, *extra], env={**self.env, **env}, capture_output=True,
                              text=True, check=False, timeout=12)

    def test_dry_run_never_calls_docker(self):
        result = self.release(DIGEST, "--dry-run")
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertEqual(json.loads(self.state.read_text())["calls"], [])
        self.assertEqual(self.dotenv.read_text(), self.original)

    def test_wrong_image_never_reports_deployed(self):
        result = self.release(SCENARIO="wrong_candidate")
        self.assertEqual(result.returncode, 2, result.stdout + result.stderr)
        state = json.loads(self.state.read_text())
        self.assertEqual(state["actual"], OLD)
        self.assertIn("SCRCPYGATE_IMAGE=scrcpygate:rollback-", self.dotenv.read_text())

    def test_failed_rollback_not_reported_healthy(self):
        result = self.release(SCENARIO="rollback_fails")
        self.assertEqual(result.returncode, 3, result.stdout + result.stderr)

    def test_compose_uses_requested_image_despite_exported_value(self):
        result = self.release(SCRCPYGATE_IMAGE=CURRENT_REF)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        state = json.loads(self.state.read_text())
        self.assertEqual(state["actual"], NEW)
        self.assertIn("KEEP=unchanged", self.dotenv.read_text())
        self.assertEqual(self.dotenv.stat().st_mode & 0o777, 0o600)
        backup, = self.dir.glob(".env.release-*.bak")
        self.assertEqual(backup.read_text(), self.original)
        self.assertEqual(backup.stat().st_mode & 0o777, 0o600)
        self.assertTrue(any("ps" in call and call[-1] == "app" for call in state["calls"]))

    def test_mutable_tag_is_pulled_even_when_it_is_the_running_ref(self):
        result = self.release(CURRENT_REF)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        state = json.loads(self.state.read_text())
        self.assertIn(["docker", "pull", CURRENT_REF], state["calls"])
        self.assertEqual(state["actual"], NEW)
        self.assertTrue(any(v == OLD and k.startswith("scrcpygate:rollback-") for k, v in state["refs"].items()))

    def test_rebound_tag_rolls_back_to_original_image(self):
        result = self.release(CURRENT_REF, SCENARIO="bad_candidate")
        self.assertEqual(result.returncode, 2, result.stdout + result.stderr)
        state = json.loads(self.state.read_text())
        self.assertEqual(state["refs"][CURRENT_REF], NEW)
        self.assertEqual(state["actual"], OLD)
        self.assertIn("SCRCPYGATE_IMAGE=scrcpygate:rollback-", self.dotenv.read_text())

    def test_pull_failure_preserves_configuration(self):
        result = self.release(CURRENT_REF, SCENARIO="pull_fails")
        self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
        self.assertEqual(self.dotenv.read_text(), self.original)
        self.assertFalse(any("up" in call for call in json.loads(self.state.read_text())["calls"]))


if __name__ == "__main__":
    unittest.main()
