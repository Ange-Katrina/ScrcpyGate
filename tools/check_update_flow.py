"""Run the updater against a disposable Compose file and simulated Docker daemon."""
import os
from pathlib import Path
import re
import shutil
import subprocess
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]
SH = shutil.which("sh") or shutil.which("sh", path="C:/Program Files/Git/bin")
HARNESS = r'''
prepare_readonly_deployment() {
  DEPLOY_NETWORK_MODE=$MODE
  PUBLIC_BASE_URL=https://example.org
  WEB_SCRCPY_BIND=127.0.0.1
  WEB_SCRCPY_PORT=6100
  DATA_DIR=./data
  UPDATE_SKIP_BACKUP=true
  UPDATE_IMAGE=local/test:next
}
compose_command_available() { :; }
detect_scrcpygate_instance() {
  EXISTING_SCRCPYGATE_STATE=running
  EXISTING_SCRCPYGATE_IMAGE=local/test:old
  EXISTING_SCRCPYGATE_CONFIG_FILES="$SCRIPT_DIR/compose.yaml"
  if [ "$MODE" != bridge ]; then EXISTING_SCRCPYGATE_CONFIG_FILES="$SCRIPT_DIR/compose.$MODE.yaml"; fi
  EXISTING_SCRCPYGATE_DATA_SOURCE=./data
}
existing_instance_can_be_managed() { :; }
prepare_data_directory() { :; }
run_docker_pull() { [ "$CASE" != pull_error ]; }
docker() {
  case "$1 $2" in
    'image tag') echo tag >>actions ;;
    'image inspect')
      case "$4" in
        *ExposedPorts*) if [ "$CASE" != legacy ]; then echo 5001/udp; fi ;;
        *Labels*) echo v2-test ;;
        *RepoDigests*) echo local/test@sha256:fixture ;;
        *Config.Env*) : ;;
        *) echo "$TARGET" ;;
      esac ;;
    'inspect --format') cat current ;;
    'port scrcpygate') [ "$CASE" = ready ] || [ -f applied ] || return 1
      [ "$CASE" != missing ] || return 1
      echo 192.0.2.10:5101 ;;
    *) return 1 ;;
  esac
}
compose() {
  if [ "$1" = -f ]; then
    [ "$CASE" != invalid ] || return 1
    if [ -n "$RENDER" ]; then "$RENDER" "$@"; fi
    return
  fi
  echo "$*" >>actions
  if grep -q '^SCRCPYGATE_IMAGE=scrcpygate:rollback-' .env; then
    echo old >current
  else
    [ "$CASE" != conflict ] || return 1
    touch applied
    echo "$TARGET" >current
  fi
}
wait_for_health() { if [ "$CASE" = unhealthy ] && [ "$(cat current)" != old ]; then exit 1; fi; }
update_service
'''


@unittest.skipUnless(SH, "requires POSIX sh")
class UpdateFlow(unittest.TestCase):
    def test_menu_layouts_keep_original_shortcuts(self):
        with tempfile.TemporaryDirectory() as folder:
            shutil.copyfile(ROOT / "deploy.sh", Path(folder) / "deploy.sh")
            for width in (40, 80):
                env = {k: os.environ[k] for k in ("PATH", "SystemRoot", "TEMP", "TMP", "HOME") if k in os.environ}
                env.update(COLUMNS=str(width), SCRCPYGATE_FORCE_INTERACTIVE="1", SCRCPYGATE_COLOR="never")
                out = subprocess.run(
                    [SH, "deploy.sh", "--menu"], cwd=folder, env=env, input="0\n",
                    capture_output=True, check=True, timeout=15, encoding="utf8",
                ).stdout
                keys = re.findall(r"\[ *(\d+)\]|^ +(\d+)\)", out, re.MULTILINE)
                self.assertCountEqual([int(a or b) for a, b in keys], range(27))
                self.assertIn("[ 4] 更新镜像" if width >= 72 else "4) 更新镜像", out)
                self.assertNotIn("\x1b", out)

    def run_case(self, case, code=0, *, mode="bridge", target="new", stock=False):
        root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        script = (ROOT / "deploy.sh").read_text(encoding="utf8").split('if [ "$ACTION" = compose ]; then')[0]
        (root / "run.sh").write_bytes((script + HARNESS).encode())
        template = (ROOT / "compose.yaml").read_bytes()
        if stock:
            result = subprocess.run(["git", "show", "207aeab:compose.yaml"], cwd=ROOT, capture_output=True)
            if result.returncode:
                self.skipTest("old template absent from shallow checkout")
            template = result.stdout
        if case == "custom":
            template += b"\n# local changes\n"
        if case == "manual":
            template = template.replace(b"${SG_RTC_UDP_BIND:-0.0.0.0}", b"127.0.0.1")
        (root / "compose.yaml").write_bytes(template)
        (root / "current").write_text("old")
        (root / ".env").write_bytes(b"SG_RTC_UDP_BIND=192.0.2.10\nSG_RTC_UDP_PORT=5101\nWEB_SCRCPY_PORT=6100\n")
        env = {k: os.environ[k] for k in ("PATH", "SystemRoot", "TEMP", "TMP", "HOME") if k in os.environ}
        binary = os.getenv("SCRCPYGATE_TEST_COMPOSE", "")
        env.update(CASE=case, MODE=mode, TARGET=target, RENDER=Path(binary).as_posix() if binary else "")
        r = subprocess.run([SH, "run.sh"], cwd=root, env=env, capture_output=True, timeout=15, encoding="utf8")
        self.assertEqual(r.returncode, code, r.stdout + r.stderr)
        if code or case == "custom" or mode != "bridge":
            self.assertEqual(template, (root / "compose.yaml").read_bytes())
        if code:
            self.assertEqual((root / "current").read_text().strip(), "old")
        return root, r.stdout

    def test_current_image_and_port_unchanged(self):
        root, out = self.run_case("ready", target="old")
        self.assertFalse((root / "actions").exists())
        self.assertIn("无需重建", out)

    def test_same_image_missing_binding(self):
        root, out = self.run_case("sync", target="old")
        self.assertIn("--force-recreate", (root / "actions").read_text())
        self.assertIn("[5/5]", out)
        self.assertIn("重新发布媒体端口", out)

    def test_old_template_and_rollback(self):
        root, out = self.run_case("migrate", target="old", stock=True)
        self.assertEqual((root / "compose.yaml").read_text().count("/udp"), 1)
        self.assertIn("192.0.2.10:5101", out)
        for case, code in (("invalid", 1), ("conflict", 2), ("unhealthy", 2), ("missing", 2)):
            with self.subTest(case=case):
                self.run_case(case, code, stock=True)

    def test_custom_and_non_bridge(self):
        self.run_case("custom", stock=True)
        root, out = self.run_case("manual", target="old")
        self.assertFalse((root / "actions").exists())
        self.assertIn("无需重建", out)
        for mode in ("host", "ws"):
            self.run_case("normal", mode=mode)
        self.run_case("legacy")
        self.run_case("pull_error", 1)
