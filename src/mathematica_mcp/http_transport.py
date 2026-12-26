"""Streamable HTTP transport for the Mathematica MCP server.

This module intentionally imports only the standard library at module scope.
Starlette, uvicorn, anyio, and server.py are imported lazily when an HTTP server
is actually built or run, so stdio startup and schema tests stay unaffected.
"""

from __future__ import annotations

import contextlib
import hmac
import ipaddress
import logging
import math
import os
import signal
import threading
from collections.abc import Iterator, Mapping
from dataclasses import dataclass
from typing import Any

logger = logging.getLogger("mathematica_mcp.http")

DEFAULT_HTTP_HOST = "127.0.0.1"
DEFAULT_HTTP_PORT = 8765
DEFAULT_HTTP_PATH = "/mcp"
HEALTH_PATH = "/healthz"
DEFAULT_SESSION_IDLE_TIMEOUT: float = 1800.0

_LOOPBACK_HOSTNAMES = frozenset({"localhost"})
_TRUE_VALUES = frozenset({"true", "1", "yes", "on"})
_FALSE_VALUES = frozenset({"false", "0", "no", "off"})
_HANDLED_SIGNALS = tuple(
    sig for sig in (signal.SIGINT, signal.SIGTERM, getattr(signal, "SIGBREAK", None)) if sig is not None
)


def is_loopback_host(host: str) -> bool:
    """Return True for loopback bind names/IPs (localhost, 127.0.0.0/8, ::1)."""
    normalized = host.strip().lower()
    if normalized in _LOOPBACK_HOSTNAMES:
        return True
    try:
        return ipaddress.ip_address(normalized).is_loopback
    except ValueError:
        return False


def _env_bool(env: Mapping[str, str], key: str, default: bool) -> bool:
    raw = env.get(key)
    if raw is None or not raw.strip():
        return default
    value = raw.strip().lower()
    if value in _TRUE_VALUES:
        return True
    if value in _FALSE_VALUES:
        return False
    raise ValueError(f"Invalid boolean value for {key}: {raw!r} (expected true/false or 1/0)")


def _env_int(env: Mapping[str, str], key: str, default: int) -> int:
    raw = env.get(key)
    if raw is None or not raw.strip():
        return default
    try:
        return int(raw.strip(), 10)
    except ValueError as exc:
        raise ValueError(f"Invalid integer value for {key}: {raw!r}") from exc


def _env_idle_timeout(env: Mapping[str, str]) -> float | None:
    raw = env.get("MATHEMATICA_HTTP_SESSION_IDLE_TIMEOUT")
    if raw is None or not raw.strip():
        return DEFAULT_SESSION_IDLE_TIMEOUT
    value = raw.strip().lower()
    if value in {"none", "0", "0.0", "off", "disable"}:
        return None
    try:
        return float(value)
    except ValueError as exc:
        raise ValueError(f"Invalid seconds value for MATHEMATICA_HTTP_SESSION_IDLE_TIMEOUT: {raw!r}") from exc


@dataclass
class HttpServerConfig:
    """Validated settings for the MCP Streamable HTTP endpoint."""

    host: str = DEFAULT_HTTP_HOST
    port: int = DEFAULT_HTTP_PORT
    path: str = DEFAULT_HTTP_PATH
    token: str | None = None
    stateless: bool = False
    json_response: bool = False
    session_idle_timeout: float | None = DEFAULT_SESSION_IDLE_TIMEOUT

    def __post_init__(self) -> None:
        self.host = self.host.strip()
        if not self.host:
            raise ValueError("HTTP host must not be empty")
        if isinstance(self.port, bool) or not isinstance(self.port, int) or not (0 <= self.port <= 65535):
            raise ValueError(f"HTTP port must be an integer in 0..65535, got {self.port!r}")
        if not self.path.startswith("/"):
            raise ValueError(f"HTTP path must start with /, got {self.path!r}")
        if self.path == HEALTH_PATH:
            raise ValueError(f"HTTP path {HEALTH_PATH!r} is reserved for the health check")
        if self.token is not None:
            self.token = self.token.strip() or None
        if self.session_idle_timeout is not None and (
            not math.isfinite(self.session_idle_timeout) or self.session_idle_timeout <= 0
        ):
            raise ValueError("session_idle_timeout must be a positive finite number of seconds or None")
        if not is_loopback_host(self.host) and not self.token:
            raise ValueError(
                f"Refusing to bind non-loopback host {self.host!r} without a bearer token. "
                "Set MATHEMATICA_HTTP_TOKEN or bind a loopback host such as 127.0.0.1."
            )

    @classmethod
    def from_env(
        cls,
        overrides: Mapping[str, Any] | None = None,
        env: Mapping[str, str] | None = None,
    ) -> HttpServerConfig:
        source: Mapping[str, str] = os.environ if env is None else env
        values: dict[str, Any] = {
            "host": source.get("MATHEMATICA_HTTP_HOST", "").strip() or DEFAULT_HTTP_HOST,
            "port": _env_int(source, "MATHEMATICA_HTTP_PORT", DEFAULT_HTTP_PORT),
            "path": source.get("MATHEMATICA_HTTP_PATH", "").strip() or DEFAULT_HTTP_PATH,
            "token": source.get("MATHEMATICA_HTTP_TOKEN") or None,
            "stateless": _env_bool(source, "MATHEMATICA_HTTP_STATELESS", False),
            "json_response": _env_bool(source, "MATHEMATICA_HTTP_JSON_RESPONSE", False),
            "session_idle_timeout": _env_idle_timeout(source),
        }
        if overrides:
            values.update(overrides)
        return cls(**values)


class BearerTokenMiddleware:
    """Minimal static Bearer-token ASGI middleware (lifespan and health check pass)."""

    def __init__(self, app: Any, token: str, *, exempt_paths: tuple[str, ...] = (HEALTH_PATH,)) -> None:
        self.app = app
        self._expected = token.encode("utf-8")
        self._exempt_paths = frozenset(exempt_paths)

    async def __call__(self, scope: dict[str, Any], receive: Any, send: Any) -> None:
        if scope.get("type") != "http" or scope.get("path", "") in self._exempt_paths:
            await self.app(scope, receive, send)
            return

        supplied: bytes | None = None
        for key, value in scope.get("headers", ()):
            if key.lower() == b"authorization":
                try:
                    header = value.decode("latin-1")
                except UnicodeDecodeError:
                    header = ""
                if header[:7].lower() == "bearer ":
                    try:
                        supplied = header[7:].strip().encode("utf-8")
                    except UnicodeEncodeError:
                        supplied = None
                break

        if supplied is not None and hmac.compare_digest(supplied, self._expected):
            await self.app(scope, receive, send)
            return

        body = b'{"error":"unauthorized","error_description":"Missing or invalid bearer token"}'
        await send(
            {
                "type": "http.response.start",
                "status": 401,
                "headers": [
                    (b"content-type", b"application/json"),
                    (b"www-authenticate", b"Bearer"),
                    (b"content-length", str(len(body)).encode("ascii")),
                ],
            }
        )
        await send({"type": "http.response.body", "body": body})


@contextlib.contextmanager
def _graceful_capture_signals(server: Any) -> Iterator[None]:
    """Install uvicorn-style exit handlers without re-raising signals afterwards.

    Uvicorn's default capture_signals re-raises the captured signal on exit after
    lifespan shutdown has already run, which makes a clean Ctrl+C / Ctrl+Break stop
    exit with a signal/KeyboardInterrupt code instead of 0. Handlers are restored.
    """
    if threading.current_thread() is not threading.main_thread():
        yield
        return
    original = {sig: signal.signal(sig, server.handle_exit) for sig in _HANDLED_SIGNALS}
    try:
        yield
    finally:
        for sig, handler in original.items():
            signal.signal(sig, handler)


async def _healthz(_request: Any) -> Any:
    from starlette.responses import JSONResponse

    return JSONResponse({"status": "ok", "transport": "streamable-http"})


def build_http_app(config: HttpServerConfig, *, server: Any = None) -> Any:
    """Build a fresh Starlette Streamable HTTP app.

    A fresh app (and therefore a fresh StreamableHTTPSessionManager) is created
    on every call because session managers cannot be restarted after run() exits.
    """
    if server is None:
        from .server import mcp as server

    app = server.streamable_http_app(
        streamable_http_path=config.path,
        json_response=config.json_response,
        stateless_http=config.stateless,
        session_idle_timeout=config.session_idle_timeout,
        host=config.host,
    )
    app.add_route(HEALTH_PATH, _healthz, methods=["GET"])
    if config.token:
        app.add_middleware(BearerTokenMiddleware, token=config.token)
    return app


def run_http(config: HttpServerConfig) -> None:
    """Run the Streamable HTTP server until shut down by signal or server stop.

    Uses the same MCP server lifespan as stdio: on server shutdown it stops
    owned WolframScript children, disconnects the addon socket, and closes the
    persistent kernel session. User-owned Mathematica front ends stay open.
    """
    import anyio
    import uvicorn

    from .server import mcp as default_server
    from .session import prewarm_kernel

    app = build_http_app(config, server=default_server)
    prewarm_kernel()

    uvicorn_config = uvicorn.Config(
        app,
        host=config.host,
        port=config.port,
        log_config=None,
        lifespan="on",
        access_log=False,
        timeout_graceful_shutdown=5,
    )
    logger.info(
        "Mathematica MCP Streamable HTTP starting on http://%s:%s%s (stateless=%s, bearer_auth=%s)",
        config.host,
        config.port,
        config.path,
        config.stateless,
        "yes" if config.token else "no",
    )

    uvicorn_server = uvicorn.Server(uvicorn_config)
    # Override signal capture on this instance to avoid uvicorn's post-shutdown
    # signal re-raise (which turns a clean Ctrl+C/Ctrl+Break stop into non-zero exit).
    uvicorn_server.capture_signals = lambda: _graceful_capture_signals(uvicorn_server)  # type: ignore[method-assign]

    async def _serve() -> None:
        await uvicorn_server.serve()

    with contextlib.suppress(KeyboardInterrupt):
        anyio.run(_serve)
    logger.info("Mathematica MCP Streamable HTTP stopped")
