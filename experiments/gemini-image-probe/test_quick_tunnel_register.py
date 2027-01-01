"""Mock-only tests. No sockets, TLS handshakes, or external requests."""

import contextlib
import http.client
import io
import time
import unittest
from types import SimpleNamespace
from unittest.mock import Mock, patch

import quick_tunnel_register as shim

SYNTHETIC_RESPONSE = b'{"result":{"test":"synthetic local response"}}'


class QuickTunnelRegisterTests(unittest.TestCase):
    def test_explicit_connect_tls_and_no_location_passthrough(self):
        output = io.StringIO()
        with (
            patch.object(shim.ssl, "create_default_context") as make_context,
            patch.object(shim.http.client, "HTTPSConnection") as connection_type,
            contextlib.redirect_stdout(output),
            contextlib.redirect_stderr(output),
        ):
            connection = connection_type.return_value
            response = connection.getresponse.return_value.__enter__.return_value
            response.length = len(SYNTHETIC_RESPONSE)
            response.status = 302
            response.read.return_value = SYNTHETIC_RESPONSE
            response.getheader.return_value = "application/json"
            result = shim._register()
        make_context.assert_called_once_with()
        connection_type.assert_called_once_with("127.0.0.1", 7897, context=make_context.return_value, timeout=8)
        connection.set_tunnel.assert_called_once_with("api.trycloudflare.com", 443)
        connection.request.assert_called_once()
        self.assertEqual(connection.request.call_args.args, ("POST", "/tunnel"))
        self.assertEqual(connection.request.call_args.kwargs["body"], b"")
        self.assertEqual(connection.request.call_args.kwargs["headers"]["Host"], "api.trycloudflare.com")
        response.getheader.assert_called_once_with("Content-Type")
        response.read.assert_called_once_with(1 << 20)
        connection.close.assert_called_once_with()
        self.assertEqual(result, (302, "application/json", SYNTHETIC_RESPONSE))
        self.assertEqual(output.getvalue(), "")

    def test_oversize_response_fails_without_reading_past_cap(self):
        with patch.object(shim.http.client, "HTTPSConnection") as connection_type:
            response = connection_type.return_value.getresponse.return_value.__enter__.return_value
            response.length = shim.MAX_RESPONSE + 1
            with self.assertRaises(shim.RegistrationError):
                shim._register()
            response.read.assert_not_called()
            response.length = None
            response.read.return_value = b"x" * shim.MAX_RESPONSE
            with self.assertRaises(shim.RegistrationError):
                shim._register()
            response.read.assert_called_once_with(shim.MAX_RESPONSE)

    def handler(self, target="/tunnel", extra_headers=()):
        handler = object.__new__(shim.RegistrationHandler)
        handler.path = target.lstrip("/") if not target.startswith("/") else "/" + target.lstrip("/")
        handler.requestline = f"POST {target} HTTP/1.1"
        handler.request_version = "HTTP/1.1"
        handler.command = "POST"
        handler.headers = http.client.HTTPMessage()
        handler.headers.add_header("Host", "127.0.0.1:18768")
        for name, value in extra_headers:
            handler.headers.add_header(name, value)
        handler.server = SimpleNamespace(server_port=18768, attempted=False, delivered=False)
        handler.wfile = io.BytesIO()
        return handler

    def test_nonempty_ambiguous_and_browser_requests_never_forward(self):
        bad = (
            ("/tunnel?query", ()),
            ("//tunnel", ()),
            ("/tunnel", (("Content-Length", "1"),)),
            ("/tunnel", (("Content-Length", "0"), ("Content-Length", "0"))),
            ("/tunnel", (("Transfer-Encoding", "chunked"),)),
            ("/tunnel", (("Origin", "https://not-an-allowed-caller.invalid"),)),
        )
        with patch.object(shim, "_register") as register:
            for target, headers in bad:
                with self.subTest(target=target, headers=headers):
                    handler = self.handler(target, headers)
                    handler.do_POST()
                    self.assertFalse(handler.server.attempted)
                    self.assertTrue(handler.close_connection)
        register.assert_not_called()

    def test_payload_goes_only_to_one_local_client(self):
        output = io.StringIO()
        handler = self.handler(extra_headers=(("Content-Length", "0"),))
        with (
            patch.object(shim, "_register", return_value=(201, "application/json", SYNTHETIC_RESPONSE)) as register,
            contextlib.redirect_stdout(output),
            contextlib.redirect_stderr(output),
        ):
            handler.do_POST()
            handler.do_POST()
            handler.log_message("synthetic log value")
        register.assert_called_once_with()
        self.assertTrue(handler.server.delivered)
        wire_bytes = handler.wfile.getvalue()
        self.assertIn(b"Content-Type: application/json", wire_bytes)
        self.assertEqual(wire_bytes.count(SYNTHETIC_RESPONSE), 1)
        self.assertIn(b"409 Conflict", wire_bytes)
        self.assertEqual(output.getvalue(), "")

    def test_listener_shutdown_race_is_silent(self):
        server = SimpleNamespace(attempted=False, handle_request=Mock(side_effect=OSError()))
        output = io.StringIO()
        with contextlib.redirect_stdout(output), contextlib.redirect_stderr(output):
            shim._wait_for_one(server, time.monotonic() + 1)
        server.handle_request.assert_called_once_with()
        self.assertEqual(output.getvalue(), "")
