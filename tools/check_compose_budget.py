"""Render Compose configurations with fake env files, without starting Docker."""

import json
import os
from pathlib import Path
import shutil
import subprocess
import tempfile
import unittest
from unittest.mock import patch

from app import deployment, runtime_settings as rt, storage


ROOT = Path(__file__).resolve().parents[1]
BUDGET = "SG_AUTO_UPLINK_MBPS"
TAG = "SCRCPYGATE_COMPOSE_AUTO_UPLINK_MBPS"
NORMAL = (
    ("compose.yaml",),
    ("compose.host.yaml",),
    ("compose.build.yaml",),
    ("compose.build.yaml", "compose.rtc.yaml"),
)
LAB = ("compose.build.yaml", "compose.rtc.yaml", "compose.rtc.lan.yaml")
VARIANTS = (*NORMAL, LAB)
EMPTY = "compose-no-budget.env"
CUSTOM = "compose-budget.env"
BLANK = "compose-blank-budget.env"
BAD = "compose-invalid-budget.env"


class ComposeBudgetTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        # The CI runner has the plugin; a standalone Compose binary works too.
        docker = shutil.which("docker")
        standalone = os.getenv("SCRCPYGATE_TEST_COMPOSE") or shutil.which("docker-compose")
        cls.command = [standalone] if standalone else ([docker, "compose"] if docker else [])
        cls.host = {k: os.environ[k] for k in ("PATH", "HOME", "DOCKER_CONFIG") if k in os.environ}
        if not cls.command or subprocess.run(
            [*cls.command, "version"], env=cls.host, capture_output=True, timeout=15,
        ).returncode:
            raise unittest.SkipTest("Docker Compose executable unavailable")

    def setUp(self):
        self.directory = Path(self.enterContext(tempfile.TemporaryDirectory()))
        for file in ROOT.glob("compose*.yaml"):
            shutil.copyfile(file, self.directory / file.name)
        for name, value in {
            EMPTY: "", CUSTOM: f"{BUDGET}=12.5\n", BLANK: f"{BUDGET}=\n", BAD: f"{BUDGET}=nan\n",
        }.items():
            (self.directory / name).write_text(value, encoding="utf-8")
        self.yaml = self.directory / "config.yaml"
        self.yaml.write_text(f"encoder:\n  {BUDGET}: 9\n", encoding="utf-8")

    def render(self, variant, *, env_file=None, shell=None):
        flags = [arg for name in variant for arg in ("-f", name)]
        if env_file is not None:
            flags[:0] = ["--env-file", env_file]
        env = {**self.host, "SG_RTC_LAB_TARGET": "192.0.2.11:5555", "SG_RTC_LAB_LAN_IP": "192.0.2.10"}
        if shell is not None:
            env[BUDGET] = shell
        result = subprocess.run(
            [*self.command, *flags, "config", "--format", "json"], env=env, cwd=self.directory,
            capture_output=True, text=True, timeout=15, check=True,
        )
        return json.loads(result.stdout)["services"]["scrcpygate"]["environment"]

    def assert_budget(self, rendered, expected, *, service=None, tag="", yaml=False, source="default"):
        self.assertEqual(rendered.get(BUDGET), service)
        self.assertEqual(rendered[TAG], tag)
        env = {k: rendered[k] for k in (BUDGET, TAG) if rendered.get(k) is not None}
        if yaml:
            env["SCRCPYGATE_CONFIG_FILE"] = str(self.yaml)
        with (patch.dict(os.environ, env, clear=True),
              patch.multiple(rt, _inherited={}, _sources={}, _live={}, shadowed=[])):
            deployment._environment()
            rt.load_defaults()
            field = next(f for f in rt.describe("{}", "")["fields"] if f["name"] == BUDGET)
            self.assertEqual((field["default"], field["source"]), (expected, source))
            # Rendered env values are defaults, not replacements for admin choices.
            rt.install({BUDGET: 25})
            with patch.object(storage, "get_settings", return_value={}):
                self.assertEqual(rt.encoder_options("test-device")[BUDGET], 25)
            with patch.object(storage, "get_settings", return_value={rt.key("test-device"): f'{{"{BUDGET}":20}}'}):
                self.assertEqual(rt.encoder_options("test-device")[BUDGET], 20)

    def test_unset_defaults_and_optional_yaml(self):
        for variant in VARIANTS:
            with self.subTest(variant=variant):
                rendered = self.render(variant)
                self.assert_budget(rendered, 10.0)
                self.assert_budget(rendered, 9, yaml=True, source="yaml")

    def test_project_dotenv_and_other_env_file_preserve_service_value(self):
        (self.directory / ".env").write_text(f"{BUDGET}=11\n", encoding="utf-8")
        for variant in NORMAL:
            with self.subTest(variant=variant):
                self.assert_budget(self.render(variant), 11.0, service="11", tag="set:11", source="env")
                rendered = self.render(variant, env_file=EMPTY)
                self.assert_budget(rendered, 11.0, service="11", yaml=True, source="env")
        # The isolated LAN profile deliberately does not import the service .env.
        self.assert_budget(self.render(LAB, env_file=EMPTY), 10.0)

    def test_custom_env_file_and_shell_override_service_value(self):
        (self.directory / ".env").write_text(f"{BUDGET}=11\n", encoding="utf-8")
        for variant in VARIANTS:
            with self.subTest(variant=variant):
                service = None if variant == LAB else "11"
                file_override = self.render(variant, env_file=CUSTOM)
                self.assert_budget(file_override, 12.5, service=service, tag="set:12.5", yaml=True, source="env")
                shell_override = self.render(variant, env_file=CUSTOM, shell="13")
                self.assert_budget(shell_override, 13.0, service=service, tag="set:13", source="env")

    def test_explicit_blank_reverts_to_yaml_or_app_default(self):
        (self.directory / ".env").write_text(f"{BUDGET}=11\n", encoding="utf-8")
        for variant in VARIANTS:
            with self.subTest(variant=variant):
                service = None if variant == LAB else "11"
                blank_file = self.render(variant, env_file=BLANK)
                self.assert_budget(blank_file, 9, service=service, tag="set:", yaml=True, source="yaml")
                blank_shell = self.render(variant, env_file=CUSTOM, shell="")
                self.assert_budget(blank_shell, 10.0, service=service, tag="set:")

    def test_invalid_override_fails_runtime_preflight(self):
        rendered = self.render(NORMAL[0], env_file=BAD)
        self.assertEqual(rendered[TAG], "set:nan")
        with patch.dict(os.environ, {TAG: rendered[TAG]}, clear=True):
            with self.assertRaisesRegex(ValueError, f"Invalid environment setting: {BUDGET}"):
                deployment._environment()
