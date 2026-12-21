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
    ("compose.ws.yaml",),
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

    def service(self, variant, *, env_file=None, shell=None):
        flags = [arg for name in variant for arg in ("-f", name)]
        if env_file is not None:
            files = env_file if isinstance(env_file, tuple) else (env_file,)
            flags[:0] = [arg for file in files for arg in ("--env-file", file)]
        env = {**self.host, "SG_RTC_LAB_TARGET": "192.0.2.11:5555", "SG_RTC_LAB_LAN_IP": "192.0.2.10"}
        if shell is not None:
            env[BUDGET] = shell
        result = subprocess.run(
            [*self.command, *flags, "config", "--format", "json"], env=env, cwd=self.directory,
            capture_output=True, text=True, timeout=15, check=True,
        )
        return json.loads(result.stdout)["services"]["scrcpygate"]

    def render(self, variant, **kwargs):
        return self.service(variant, **kwargs)["environment"]

    def test_port_file_preserves_rtc_policy_and_addresses(self):
        from app.rtc_bridge import RTCBridge

        project = dict(SG_RTC_ENABLED="false", SG_RTC_TARGET="192.0.2.21:5555", SCRCPY_SERVER_VERSION="5.1",
                       SG_RTC_LAN_IP="192.0.2.22", SG_RTC_PUBLIC_HOST="rtc.example.org", SG_RTC_PUBLIC_PORT="55001")
        (self.directory / ".env").write_text("".join(f"{k}={v}\n" for k, v in project.items()), encoding="utf-8")
        (self.directory / EMPTY).write_text("WEB_SCRCPY_PORT=5100\n", encoding="utf-8")
        for variant in NORMAL:
            env = {k: v for k, v in self.render(variant, env_file=EMPTY).items() if v is not None}
            with (self.subTest(variant=variant), patch.dict(os.environ, env, clear=True),
                  patch.multiple(rt, _inherited={}, _sources={}, _live={}, shadowed=[])):
                deployment._environment()
                rt.load_defaults()
                self.assertEqual({k: rt.environment_value(k) for k in project}, project)
                self.assertFalse(RTCBridge.allowed(project["SG_RTC_TARGET"], True))
                self.assertTrue(RTCBridge.device_enabled(project["SG_RTC_TARGET"]))
                self.assertFalse(RTCBridge.device_enabled("other", True))
                self.assertEqual(rt.rtc_addresses()["public_port"], 55001)

    def test_explicit_rtc_overrides_and_lab_isolation(self):
        (self.directory / ".env").write_text("SG_RTC_ENABLED=true\nSG_RTC_PUBLIC_HOST=old.example.org\n", encoding="utf-8")
        (self.directory / CUSTOM).write_text(
            "SG_RTC_ENABLED=false\nSCRCPY_SERVER_VERSION=3.1\nSG_RTC_TARGET=other\nSG_RTC_PUBLIC_HOST=\n",
            encoding="utf-8")
        for variant in VARIANTS:
            env = {k: v for k, v in self.render(variant, env_file=CUSTOM).items() if v is not None}
            with self.subTest(variant=variant), patch.dict(os.environ, env, clear=True):
                self.assertEqual(rt.environment_value("SG_RTC_ENABLED"), "false")
                self.assertEqual(rt.environment_value("SG_RTC_PUBLIC_HOST"), "")
                self.assertEqual(rt.environment_value("SG_RTC_TARGET"), "192.0.2.11:5555" if variant == LAB else "other")
                self.assertEqual(rt.environment_value("SCRCPY_SERVER_VERSION"), "5.1" if variant == LAB else "3.1")

    @unittest.skipIf(os.name == "nt", "POSIX shell deployment")
    def test_deploy_compose_loads_project_first(self):
        shutil.copyfile(ROOT / "deploy.sh", self.directory / "deploy.sh")
        stub = self.directory / "docker"
        stub.write_text('#!/bin/sh\nprintf "%s\\n" "$@"\n', encoding="utf-8")
        stub.chmod(0o700)
        env = dict(self.host, PATH=str(self.directory) + os.pathsep + os.defpath)
        cmd = ["sh", "deploy.sh", "--compose", "--env-file", "ports.env", "config"]
        self.assertNotEqual(subprocess.run(cmd, cwd=self.directory, env=env, capture_output=True).returncode, 0)
        root = self.directory.resolve()
        for mode, file in (("bridge", "compose.yaml"), ("ws", "compose.ws.yaml"), ("host", "compose.host.yaml")):
            (root / ".env").write_text(f"SCRCPYGATE_NETWORK_MODE={mode}\n", encoding="utf-8")
            args = subprocess.check_output(cmd, cwd=root, env=env, text=True).splitlines()
            self.assertEqual(args, ["compose", "--env-file", str(root / ".env"), "--file",
                                    str(root / file), "--env-file", "ports.env", "config"])

    def test_layered_port_file_keeps_deployment(self):
        project = dict(SCRCPYGATE_IMAGE="local/audit:pinned", WEB_SCRCPY_DATA_HOST="./persistent",
                       SG_RTC_UDP_PORT="5101", SG_RTC_UDP_BIND="192.0.2.5", SG_RTC_IPS="192.0.2.5",
                       SESSION_COOKIE_SECURE="true", TRUST_PROXY="true", ALLOWED_HOSTS="example.org",
                       ALAS_TOKEN_ENCRYPTION_KEY="fixture-only", ADB_SERVER_SOCKET="localfilesystem:/tmp/test.sock")
        (self.directory / ".env").write_text("".join(f"{k}={v}\n" for k, v in project.items()), encoding="utf-8")
        (self.directory / EMPTY).write_text("WEB_SCRCPY_PORT=6100\n", encoding="utf-8")
        for variant in NORMAL:
            with self.subTest(variant=variant):
                svc = self.service(variant, env_file=(".env", EMPTY))
                self.assertEqual(svc["image"], project["SCRCPYGATE_IMAGE"])
                data, = (v for v in svc["volumes"] if v["target"] == "/app/data")
                self.assertEqual(Path(data["source"]).name, "persistent")
                for k in project.keys() - {"WEB_SCRCPY_DATA_HOST", "SG_RTC_UDP_BIND"}:
                    self.assertEqual(svc["environment"][k], project[k])
                if variant == ("compose.host.yaml",):
                    self.assertEqual(svc["environment"]["WEB_SCRCPY_INTERNAL_BIND"], "127.0.0.1")
                    self.assertEqual(svc["environment"]["WEB_SCRCPY_INTERNAL_PORT"], "6100")
                    continue
                ports = {(p["protocol"], p["host_ip"], str(p["published"])) for p in svc["ports"]}
                expected = {("tcp", "127.0.0.1", "6100")}
                if variant != ("compose.ws.yaml",):
                    expected.add(("udp", "192.0.2.5", "5101"))
                self.assertEqual(ports, expected)

    def test_lab_drops_inherited_credentials(self):
        keys = ("INITIAL_ADMIN_PASSWORD", "INITIAL_ADMIN_PASSWORD_FILE", "ALAS_TOKEN_ENCRYPTION_KEY",
                "ALAS_TOKEN_ENCRYPTION_KEY_PREVIOUS", "GEO_LICENSE_KEY", "GEO_LICENSE_KEY_PREVIOUS",
                "GEO_LICENSE_KEY_FILE", "SCRCPYGATE_CONFIG_FILE", "PIP_INDEX_URL")
        with patch.dict(self.host, dict.fromkeys(keys, "synthetic-only")):
            self.assertNotIn("synthetic-only", json.dumps(self.service(LAB, env_file=EMPTY)))

    def test_gateway_udp_port_and_private_http(self):
        for variant in NORMAL:
            with self.subTest(variant=variant):
                service = self.service(variant)
                self.assertEqual(service['environment']['SG_RTC_UDP_PORT'], '5001')
                if variant == ('compose.host.yaml',):
                    self.assertFalse(service.get('ports'))
                    continue
                self.assertEqual(service["environment"]["WEB_SCRCPY_INTERNAL_PORT"], "5000")
                self.assertNotIn("%!s(", json.dumps(service))
                ports = {(item['protocol'], item['target'], str(item['published']), item['host_ip'])
                         for item in service['ports']}
                if variant == ('compose.ws.yaml',):
                    self.assertEqual(ports, {('tcp', 5000, '5000', '127.0.0.1')})
                    with (patch.dict(os.environ, SCRCPYGATE_WS_ONLY=service['environment']['SCRCPYGATE_WS_ONLY']),
                          patch.object(rt, '_live', {'SG_RTC_ENABLED': True})):
                        self.assertFalse(rt.webrtc_enabled())
                    continue
                self.assertEqual(ports, {('tcp', 5000, '5000', '127.0.0.1'), ('udp', 5001, '5001', '0.0.0.0')})
        (self.directory / '.env').write_text('SG_RTC_UDP_BIND=192.168.1.25\nSG_RTC_UDP_PORT=5100\n'
                                              'SG_RTC_PUBLIC_PORT=55001\n', encoding='utf-8')
        service = self.service(NORMAL[0])
        udp, = (p for p in service['ports'] if p['protocol'] == 'udp')
        self.assertEqual((udp['host_ip'], udp['target'], str(udp['published'])), ('192.168.1.25', 5100, '5100'))
        self.assertEqual(service['environment']['SG_RTC_UDP_PORT'], '5100')
        self.assertEqual(service['environment']['SG_RTC_PUBLIC_PORT'], '55001')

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
