"""Exercise the frozen entry point without starting a server or a VM."""
import os
from pathlib import Path
import runpy
import sys
from types import SimpleNamespace
import unittest
from unittest.mock import patch


SCRIPT = Path(__file__).resolve().parents[1] / "scripts/service.py"


class DesktopTLSTests(unittest.TestCase):
    def launch(self, *args, platform="darwin", env=None, bundle=True):
        observed = []

        def start(*_):
            observed.append(dict(os.environ))

        modules = {name: SimpleNamespace(main=start) for name in ("chaathans.cli", "chaathans.review_image.gateway")}
        with patch.dict(sys.modules, modules), patch.object(sys, "platform", platform), \
             patch.object(sys, "argv", [str(SCRIPT), *args]), patch.dict(os.environ, env or {}, clear=True), \
             patch("os.path.isfile", return_value=bundle), self.assertRaises(SystemExit):
            runpy.run_path(str(SCRIPT), run_name="__main__")
        return observed[0]

    def test_macos_service_and_isolated_gateway_use_system_certificates(self):
        for args in (("serve",), ("--review-gateway", "/tmp/gateway")):
            with self.subTest(args=args):
                self.assertEqual(self.launch(*args)["SSL_CERT_FILE"], "/etc/ssl/cert.pem")

    def test_preserves_trust_overrides_and_platform_defaults(self):
        for name in ("SSL_CERT_FILE", "SSL_CERT_DIR"):
            env = {name: "/private/custom-trust"}
            self.assertEqual(self.launch("serve", env=env), env)
        self.assertNotIn("SSL_CERT_FILE", self.launch("serve", platform="linux"))
        self.assertNotIn("SSL_CERT_FILE", self.launch("serve", bundle=False))
