"""One-shot Cloudflare Quick Tunnel registration through the required HTTP proxy."""

from __future__ import annotations

import argparse
import http.client
import ssl
import sys
import threading
import time
from http.server import BaseHTTPRequestHandler, HTTPServer
from socketserver import TCPServer

LOOPBACK = "127.0.0.1"
PROXY_PORT = 7897
API_HOST = "api.trycloudflare.com"
REGISTER_PATH = "/tunnel"
DEFAULT_PORT = 18768
MAX_RESPONSE = 1 << 20
WINDOW_SECONDS = 45
RESERVED_PORTS = {7897, 8765, 8766, 9881, 18765, 18766, 20241, 28241}


class RegistrationError(Exception):
    """Upstream registration did not yield a bounded, complete response."""


def _register() -> tuple[int, str | None, bytes]:
    context = ssl.create_default_context()
    connection = http.client.HTTPSConnection(LOOPBACK, PROXY_PORT, context=context, timeout=8)
    try:
        connection.set_tunnel(API_HOST, 443)
        connection.request(
            "POST",
            REGISTER_PATH,
            body=b"",
            headers={
                "Host": API_HOST,
                "Content-Type": "application/json",
                "Accept-Encoding": "identity",
                "User-Agent": "GeminiImageProbe-QuickRegistration/1.0",
            },
        )
        with connection.getresponse() as response:
            size = response.length
            if size is not None and size > MAX_RESPONSE:
                raise RegistrationError
            body = response.read(MAX_RESPONSE)
            # At the cap an undelimited body cannot be proved complete without another read.
            if (size is None and len(body) >= MAX_RESPONSE) or (size is not None and len(body) != size):
                raise RegistrationError
            content_type = response.getheader("Content-Type")
            if content_type and (len(content_type) > 256 or not all(" " <= c <= "~" for c in content_type)):
                content_type = None
            # Never forward Location, cookies, or other upstream headers.
            return response.status, content_type, body
    finally:
        connection.close()


class RegistrationServer(HTTPServer):
    allow_reuse_address = False
    attempted = False
    delivered = False

    def server_bind(self):
        TCPServer.server_bind(self)  # Avoid HTTPServer's reverse DNS lookup.
        self.server_name, self.server_port = self.server_address

    def get_request(self):
        request, address = super().get_request()
        request.settimeout(3)
        return request, address

    def handle_error(self, request, client_address):
        # socketserver normally writes a traceback; leave only the fixed CLI outcome.
        pass


class RegistrationHandler(BaseHTTPRequestHandler):
    def log_message(self, format, *args):
        pass

    def send_error(self, code, message=None, explain=None):
        self._reply(code)

    def _reply(self, status: int, content_type: str | None = None, body: bytes = b"") -> None:
        self.close_connection = True
        self.send_response_only(status)
        if content_type:
            self.send_header("Content-Type", content_type)
        if not (100 <= status < 200 or status in (204, 304)):
            self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("Connection", "close")
        self.end_headers()
        if body and self.command != "HEAD":
            self.wfile.write(body)

    def do_POST(self):
        # BaseHTTPRequestHandler may normalize request targets beginning with two slashes.
        if self.path != REGISTER_PATH or self.requestline.split()[1] != REGISTER_PATH:
            self._reply(404)
            return
        if self.headers.get_all("Host") != [f"{LOOPBACK}:{self.server.server_port}"] or "Origin" in self.headers:
            self._reply(403)
            return
        if self.headers.get_all("Content-Length", []) not in ([], ["0"]) or (
            "Transfer-Encoding" in self.headers or "Expect" in self.headers
        ):
            self._reply(400)
            return
        if self.server.attempted:
            self._reply(409)
            return
        self.server.attempted = True
        try:
            status, content_type, body = _register()
        except (OSError, http.client.HTTPException, RegistrationError):
            self._reply(502)
            return
        self._reply(status, content_type, body)
        self.server.delivered = 200 <= status < 300


def _wait_for_one(server: RegistrationServer, deadline: float) -> None:
    while not server.attempted:
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            return
        server.timeout = remaining
        try:
            server.handle_request()
        except (OSError, ValueError):
            # Closing the listener at the hard deadline can interrupt its selector.
            return


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--port", type=int, default=DEFAULT_PORT, help="loopback listener (default: 18768)")
    args = parser.parse_args(argv)
    if not 1024 <= args.port <= 65535 or args.port in RESERVED_PORTS:
        parser.error("--port must be a non-reserved port between 1024 and 65535")
    try:
        with RegistrationServer((LOOPBACK, args.port), RegistrationHandler) as server:
            deadline = time.monotonic() + WINDOW_SECONDS
            # A process-level deadline also bounds peers that send data slowly but never go idle.
            worker = threading.Thread(target=_wait_for_one, args=(server, deadline), daemon=True)
            print("ready", flush=True)
            worker.start()
            worker.join(max(0, deadline - time.monotonic()))
            if not worker.is_alive() and server.delivered:
                return 0
    except (OSError, RuntimeError, KeyboardInterrupt):
        pass
    print("registration failed", file=sys.stderr, flush=True)
    return 1


if __name__ == "__main__":
    raise SystemExit(main())
