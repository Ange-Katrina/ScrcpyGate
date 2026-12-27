"""Validate both entry points without Docker Engine or a real .env."""
import json
import os
from pathlib import Path
import shutil
import subprocess
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]


class ComposeTests(unittest.TestCase):
    def render(self, file, **env):
        """Use an empty project directory so the operator's configuration cannot affect the result."""
        standalone = os.getenv("SCRCPYGATE_TEST_COMPOSE") or shutil.which("docker-compose")
        command = [standalone] if standalone else ["docker", "compose"]
        if not shutil.which(command[0]):
            self.skipTest("Compose unavailable")
        with tempfile.TemporaryDirectory() as directory:
            for name in {"compose.yaml", file}:
                shutil.copyfile(ROOT / name, Path(directory, name))
            host = {key: os.environ[key] for key in ("PATH", "HOME", "SYSTEMROOT", "USERPROFILE") if key in os.environ}
            result = subprocess.run(
                [*command, "-f", file, "config", "--format", "json"], cwd=directory,
                check=True, capture_output=True, timeout=30, env={**host, **env},
            )
            return json.loads(result.stdout)

    def test_gateway(self):
        """Only loopback HTTP is published, with no companion on a standalone boot."""
        base = self.render("compose.yaml")
        self.assertEqual(set(base["services"]), {"scrcpygate"})
        gateway = base["services"]["scrcpygate"]
        self.assertNotIn("SCRCPYGATE_BUNDLE_CONFIG", gateway["environment"])
        self.assertEqual(gateway["image"], "ghcr.io/neanc/scrcpygate:latest")
        self.assertNotIn("build", gateway)
        port, = gateway["ports"]
        self.assertEqual((port["host_ip"], port["published"], port["target"]), ("127.0.0.1", "5000", 5000))
        self.assertFalse(gateway.get("privileged"))
        self.assertEqual(gateway["cap_drop"], ["ALL"])

    def test_use_loaded_image(self):
        """Both entry points can consume a locally imported gateway without a build context."""
        for name in ("compose.yaml", "compose.full.yaml"):
            model = self.render(name, SCRCPYGATE_IMAGE="scrcpygate-ci:amd64")
            self.assertEqual(model["services"]["scrcpygate"]["image"], "scrcpygate-ci:amd64")

    def test_full(self):
        """The gateway owns the shared configuration and only ReDroid needs privilege."""
        url = "https://gate.example.org"
        model = self.render("compose.full.yaml", PUBLIC_BASE_URL=url, WEB_SCRCPY_PORT="15400")
        services = model["services"]
        self.assertEqual(set(services), {"scrcpygate", "redroid", "alas"})
        gateway, alas, redroid = (services[key] for key in ("scrcpygate", "alas", "redroid"))
        self.assertEqual(gateway["image"], "ghcr.io/neanc/scrcpygate:latest")
        self.assertNotIn("build", gateway)
        self.assertEqual(gateway["ports"][0]["published"], "15400")
        self.assertEqual(alas["environment"]["PYTHONPATH"], "/link/overlay")
        self.assertIn(alas["healthcheck"]["start_period"], {"30m", "30m0s"})
        self.assertFalse(any(v["type"] == "bind" for svc in services.values() for v in svc["volumes"]))
        self.assertEqual(gateway["environment"]["PUBLIC_BASE_URL"], url)
        self.assertEqual(gateway["environment"]["SCRCPYGATE_BUNDLE_CONFIG"], "/app/link/config.json")
        self.assertTrue(redroid["privileged"])
        self.assertIn("sys.boot_completed", str(redroid["healthcheck"]))
        self.assertEqual(set(gateway["cap_drop"]), {"ALL"})
        self.assertFalse(alas.get("privileged"))
        self.assertFalse(redroid.get("ports") or alas.get("ports"))
        self.assertEqual(alas["image"], "ghcr.io/neanc/alas-pixi-alpine:latest")
        self.assertNotIn("--run", str(alas["command"]))
        mounts = {v["source"]: v for v in alas["volumes"]}
        self.assertTrue(mounts["link"]["read_only"])
        self.assertNotIn("data", mounts)
        self.assertNotIn("PUBLIC_BASE_URL", alas["environment"])
        self.assertNotEqual(model["name"], self.render("compose.yaml")["name"])
