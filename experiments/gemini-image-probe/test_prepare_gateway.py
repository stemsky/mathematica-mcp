"""Offline tests: only source text and disposable synthetic state are used."""

import contextlib
import io
import json
import runpy
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import prepare_gateway as gateway

ORIGIN = "https://local-test-fixture.trycloudflare.com"
NAMED_ORIGIN = "https://gemini-image-probe.bitconcevol.online"
FAKE_PASSWORD = "mock-value-not-a-secret"
BRIDGE_SOURCE = gateway.WORKSPACE_ROOT / "gemini-mcp-bridge"
REPO = Path(__file__).resolve().parents[2]
FAKE_BRIDGE = REPO / "tests" / "fixtures" / "gemini_bridge_server.py.txt"
BRIDGE_PATCHER = REPO / "scripts" / "windows" / "patch_gemini_bridge_screenshot.py"


class PrepareGatewayTests(unittest.TestCase):
    def setUp(self):
        scratch = tempfile.TemporaryDirectory(prefix="gemini-probe-preparer-test-")
        self.addCleanup(scratch.cleanup)
        self.root = Path(scratch.name)
        self.source = self.root / "source"
        self.source.mkdir()
        self.runtime = self.root / "new-runtime"

    def copy_source_fixture(self):
        for name in ("server.py", "oauth_store.py"):
            path = BRIDGE_SOURCE / name
            if not path.is_file():
                self.skipTest("Sibling bridge source checkout is not available")
            (self.source / name).write_bytes(path.read_bytes())

    def test_creates_only_new_runtime_and_uses_local_oauth_code(self):
        self.copy_source_fixture()
        for name in ("bridge-config.json", "oauth-store.json", "bridge.log", "cloudflared-config.yml"):
            (self.source / name).write_text("synthetic decoy; must not be copied", encoding="utf-8")
        output = io.StringIO()
        with (
            contextlib.redirect_stdout(output),
            patch.object(gateway.secrets, "token_urlsafe", return_value=FAKE_PASSWORD) as random,
        ):
            result = gateway.main(
                [
                    "--source-dir",
                    str(self.source),
                    "--runtime-dir",
                    str(self.runtime),
                    "--public-url",
                    ORIGIN,
                ]
            )
        self.assertEqual(result, 0)
        random.assert_called_once_with(32)
        self.assertFalse(FAKE_PASSWORD in output.getvalue(), "CLI leaked the approval value")
        self.assertEqual(
            {path.name for path in self.runtime.iterdir()},
            {"server.py", "oauth_store.py", "bridge-config.json", "approval-password.txt"},
        )
        config = json.loads((self.runtime / "bridge-config.json").read_text(encoding="utf-8"))
        self.assertTrue(config.pop("approval_password") == FAKE_PASSWORD, "config has incorrect approval value")
        self.assertTrue(
            (self.runtime / "approval-password.txt").read_text(encoding="utf-8").strip() == FAKE_PASSWORD,
            "local approval file has incorrect value",
        )
        self.assertEqual(config, {"public_url": ORIGIN, "listen_host": "127.0.0.1", "listen_port": 18766})
        self.assertEqual((self.runtime / "oauth_store.py").read_bytes(), (self.source / "oauth_store.py").read_bytes())
        server_path = self.runtime / "server.py"
        server = server_path.read_text(encoding="utf-8")
        self.assertIn('HTTPConnection("127.0.0.1", 18765, timeout=600)', server)
        self.assertIn("Gemini Image Probe 本地授权审批", server)
        self.assertNotIn("Mathematica MCP 本地授权审批", server)
        self.assertNotIn("fwd_headers[MCP_RESULT_FORMAT_HEADER] =", server)
        # A non-main module name imports only the disposable generated file, without serving.
        module = runpy.run_path(str(server_path), run_name="offline_test_gateway")
        self.assertEqual(module["_OAUTH_MODULE"].__file__, str((self.runtime / "oauth_store.py").resolve()))
        self.assertEqual(Path(module["STORE"].store_path), self.runtime.resolve() / "oauth-store.json")
        self.assertEqual(module["STORE"].data, {"clients": {}, "access_tokens": {}, "refresh_tokens": {}})
        self.assertFalse((self.runtime / "oauth-store.json").exists())

    def test_accepts_exact_named_probe_origin(self):
        self.copy_source_fixture()
        with patch.object(gateway.secrets, "token_urlsafe", return_value=FAKE_PASSWORD):
            runtime = gateway.prepare_gateway(self.source, self.runtime, NAMED_ORIGIN)
        config = json.loads((runtime / "bridge-config.json").read_text(encoding="utf-8"))
        self.assertEqual(config["public_url"], NAMED_ORIGIN)
        self.assertFalse((runtime / "oauth-store.json").exists())

    def test_generated_probe_omits_both_selectors_with_original_or_patched_bridge(self):
        base = FAKE_BRIDGE.read_bytes()
        patcher = runpy.run_path(str(BRIDGE_PATCHER))
        state, patched = patcher["preview"](base)
        self.assertEqual(state, "unpatched")
        (self.source / "oauth_store.py").write_text("class OAuthStore:\n    pass\n", encoding="utf-8")
        for name, contents in (("original", base), ("patched", patched)):
            with self.subTest(source=name):
                runtime = self.root / name
                (self.source / "server.py").write_bytes(contents)
                with patch.object(gateway.secrets, "token_urlsafe", return_value=FAKE_PASSWORD):
                    gateway.prepare_gateway(self.source, runtime, NAMED_ORIGIN)
                server = (runtime / "server.py").read_text(encoding="utf-8")
                self.assertIn('HTTPConnection("127.0.0.1", 18765, timeout=600)', server)
                self.assertNotIn("fwd_headers[MCP_RESULT_FORMAT_HEADER] =", server)
                self.assertNotIn("fwd_headers[MCP_SCREENSHOT_FORMAT_HEADER] =", server)
                self.assertFalse((runtime / "oauth-store.json").exists())

    def test_drifted_screenshot_injection_is_rejected_before_writing(self):
        patcher = runpy.run_path(str(BRIDGE_PATCHER))
        _, source = patcher["preview"](FAKE_BRIDGE.read_bytes())
        source = source.replace(b' = "embedded-resource"', b' = "unexpected"', 1)
        (self.source / "server.py").write_bytes(source)
        (self.source / "oauth_store.py").write_text("class OAuthStore:\n    pass\n", encoding="utf-8")
        with (
            patch.object(gateway.secrets, "token_urlsafe") as random,
            self.assertRaisesRegex(gateway.PreparationError, "Unexpected bridge screenshot format injection"),
        ):
            gateway.prepare_gateway(self.source, self.runtime, NAMED_ORIGIN)
        random.assert_not_called()
        self.assertFalse(self.runtime.exists())

    def test_rejects_non_tunnel_origins_before_any_writes(self):
        for origin in (
            "https://mcp-mma.bitconcevol.online",
            "https://mcp-mma.bitconcevol.online/mcp",
            "https://bitconcevol.online",
            "https://other.bitconcevol.online",
            "https://*.bitconcevol.online",
            "http://gemini-image-probe.bitconcevol.online",
            "https://GEMINI-IMAGE-PROBE.bitconcevol.online",
            NAMED_ORIGIN + "/mcp",
            NAMED_ORIGIN + "/",
            NAMED_ORIGIN + "?query=1",
            NAMED_ORIGIN + "#fragment",
            NAMED_ORIGIN + ":443",
            NAMED_ORIGIN + ".invalid",
            NAMED_ORIGIN + "@invalid.example",
            "http://local-test-fixture.trycloudflare.com",
            ORIGIN + "/mcp",
            ORIGIN + "/",
            ORIGIN + ".invalid",
            ORIGIN + ":443",
            ORIGIN + "@invalid.example",
            "https://api.trycloudflare.com",
        ):
            with self.subTest(origin=origin), self.assertRaises(gateway.PreparationError):
                gateway.prepare_gateway(self.source, self.runtime, origin)
            self.assertFalse(self.runtime.exists())

    def test_rejects_unsafe_ports_before_any_writes(self):
        for probe, listen in ((8765, 18766), (18765, 8766), (7897, 18766), (18765, 18765), (0, 65536)):
            with self.subTest(probe=probe, listen=listen), self.assertRaises(gateway.PreparationError):
                gateway.prepare_gateway(self.source, self.runtime, ORIGIN, probe, listen)
            self.assertFalse(self.runtime.exists())

    def test_rejects_existing_directory_and_protected_trees(self):
        self.runtime.mkdir()
        marker = self.runtime / "untouched"
        marker.write_text("keep this fixture", encoding="utf-8")
        with self.assertRaisesRegex(gateway.PreparationError, "must not exist"):
            gateway.prepare_gateway(self.source, self.runtime, ORIGIN)
        self.assertEqual(marker.read_text(encoding="utf-8"), "keep this fixture")
        with self.assertRaisesRegex(gateway.PreparationError, "outside"):
            gateway.prepare_gateway(self.source, self.source / "nested", ORIGIN)
        with (
            patch.object(gateway, "WORKSPACE_ROOT", self.root.resolve()),
            self.assertRaisesRegex(gateway.PreparationError, "outside"),
        ):
            gateway.prepare_gateway(self.source, self.root / "workspace-nested", ORIGIN)
        self.assertFalse((self.source / "nested").exists())
        self.assertFalse((self.root / "workspace-nested").exists())

    def test_changed_anchor_stops_before_secret_generation_or_writes(self):
        self.copy_source_fixture()
        path = self.source / "server.py"
        source = path.read_bytes().replace(b'HTTPConnection("127.0.0.1", 8765,', b'HTTPConnection("127.0.0.1", 9000,')
        path.write_bytes(source)
        with (
            patch.object(gateway.secrets, "token_urlsafe") as random,
            self.assertRaisesRegex(gateway.PreparationError, "loopback upstream"),
        ):
            gateway.prepare_gateway(self.source, self.runtime, ORIGIN)
        random.assert_not_called()
        self.assertFalse(self.runtime.exists())
