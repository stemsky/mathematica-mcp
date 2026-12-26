"""Offline tests for Streamable HTTP configuration, auth, and CLI wiring."""

from __future__ import annotations

import json
import os
import runpy
import sys
import types
from typing import Any
from unittest.mock import MagicMock

import pytest

from mathematica_mcp import cli, http_transport
from mathematica_mcp.http_transport import HttpServerConfig, build_http_app


@pytest.fixture(autouse=True)
def _clean_http_env(monkeypatch):
    for key in (
        "MATHEMATICA_HTTP_HOST",
        "MATHEMATICA_HTTP_PORT",
        "MATHEMATICA_HTTP_PATH",
        "MATHEMATICA_HTTP_TOKEN",
        "MATHEMATICA_HTTP_STATELESS",
        "MATHEMATICA_HTTP_JSON_RESPONSE",
        "MATHEMATICA_HTTP_SESSION_IDLE_TIMEOUT",
        "MATHEMATICA_TRANSPORT",
    ):
        monkeypatch.delenv(key, raising=False)


def test_defaults_and_env_overrides():
    cfg = HttpServerConfig.from_env(env={})
    assert cfg.host == "127.0.0.1"
    assert cfg.port == 8765
    assert cfg.path == "/mcp"
    assert cfg.token is None
    assert cfg.stateless is False
    assert cfg.json_response is False
    assert cfg.session_idle_timeout == 1800.0

    env = {
        "MATHEMATICA_HTTP_HOST": " localhost ",
        "MATHEMATICA_HTTP_PORT": " 9001 ",
        "MATHEMATICA_HTTP_PATH": "/custom",
        "MATHEMATICA_HTTP_TOKEN": "  top-secret  ",
        "MATHEMATICA_HTTP_STATELESS": "YES",
        "MATHEMATICA_HTTP_JSON_RESPONSE": "1",
        "MATHEMATICA_HTTP_SESSION_IDLE_TIMEOUT": "45.5",
    }
    cfg2 = HttpServerConfig.from_env({"port": 0}, env=env)
    assert cfg2.host == "localhost"
    assert cfg2.port == 0
    assert cfg2.path == "/custom"
    assert cfg2.token == "top-secret"
    assert cfg2.stateless is True
    assert cfg2.json_response is True
    assert cfg2.session_idle_timeout == 45.5

    none_timeout = HttpServerConfig.from_env(env={"MATHEMATICA_HTTP_SESSION_IDLE_TIMEOUT": "none"})
    assert none_timeout.session_idle_timeout is None


@pytest.mark.parametrize(
    "kwargs",
    [
        {"port": 70000},
        {"port": -1},
        {"port": True},
        {"path": "mcp"},
        {"path": "/healthz"},
        {"host": "  "},
        {"session_idle_timeout": -1.0},
        {"session_idle_timeout": float("inf")},
    ],
)
def test_invalid_config_values(kwargs):
    with pytest.raises(ValueError):
        HttpServerConfig(**kwargs)


def test_invalid_env_strings_raise_value_error():
    with pytest.raises(ValueError, match="MATHEMATICA_HTTP_PORT"):
        HttpServerConfig.from_env(env={"MATHEMATICA_HTTP_PORT": "not-a-port"})
    with pytest.raises(ValueError, match="MATHEMATICA_HTTP_STATELESS"):
        HttpServerConfig.from_env(env={"MATHEMATICA_HTTP_STATELESS": "maybe"})
    with pytest.raises(ValueError, match="MATHEMATICA_HTTP_SESSION_IDLE_TIMEOUT"):
        HttpServerConfig.from_env(env={"MATHEMATICA_HTTP_SESSION_IDLE_TIMEOUT": "soon"})


@pytest.mark.parametrize("host", ["0.0.0.0", "::", "192.168.1.50", "example.com"])
def test_non_loopback_requires_token(host):
    with pytest.raises(ValueError, match="bearer token"):
        HttpServerConfig(host=host)
    cfg = HttpServerConfig(host=host, token="secret-token")
    assert cfg.token == "secret-token"


@pytest.mark.parametrize("host", ["127.0.0.1", "localhost", "::1", "127.0.0.2"])
def test_loopback_allowed_without_token(host):
    assert HttpServerConfig(host=host).token is None


async def _call_asgi(app: Any, scope: dict[str, Any]) -> tuple[int | None, dict[bytes, bytes], bytes]:
    status: list[int | None] = [None]
    headers: dict[bytes, bytes] = {}
    chunks: list[bytes] = []

    async def receive():
        return {"type": "http.request", "body": b"", "more_body": False}

    async def send(message: dict[str, Any]):
        if message["type"] == "http.response.start":
            status[0] = message["status"]
            headers.update(message.get("headers", []))
        elif message["type"] == "http.response.body":
            chunks.append(message.get("body", b""))

    await app(scope, receive, send)
    return status[0], headers, b"".join(chunks)


async def test_bearer_middleware_auth_and_exemptions():
    called: list[str] = []

    async def inner(scope, receive, send):
        called.append(scope.get("type", ""))
        if scope.get("type") == "http":
            await send({"type": "http.response.start", "status": 200, "headers": []})
            await send({"type": "http.response.body", "body": b"ok"})

    guarded = http_transport.BearerTokenMiddleware(inner, "s3cr3t")
    base = {"type": "http", "headers": []}

    status, headers, _ = await _call_asgi(guarded, {**base, "path": "/mcp"})
    assert status == 401
    assert headers[b"www-authenticate"] == b"Bearer"
    assert called == []

    bad_auth = [(b"authorization", b"Bearer wrong")]
    status, _, _ = await _call_asgi(guarded, {**base, "path": "/mcp", "headers": bad_auth})
    assert status == 401

    scheme_test = [(b"authorization", b"bEaReR   s3cr3t  ")]
    status, _, body = await _call_asgi(guarded, {**base, "path": "/mcp", "headers": scheme_test})
    assert status == 200 and body == b"ok"

    status, _, _ = await _call_asgi(guarded, {**base, "path": "/healthz"})
    assert status == 200
    status, _, _ = await _call_asgi(guarded, {"type": "lifespan", "headers": []})
    assert status is None
    assert called == ["http", "http", "lifespan"]


async def test_build_http_app_routes_and_lifespan():
    from mathematica_mcp.mcp_compat import MCPServer

    srv = MCPServer("http-unit-test")
    app = build_http_app(HttpServerConfig(path="/custom", token="tok123"), server=srv)
    route_paths = {getattr(r, "path", None) for r in app.routes}
    assert "/custom" in route_paths
    assert "/healthz" in route_paths

    # Health check is reachable without token through the full Starlette middleware stack
    status, _, body = await _call_asgi(
        app,
        {
            "type": "http",
            "http_version": "1.1",
            "method": "GET",
            "scheme": "http",
            "path": "/healthz",
            "raw_path": b"/healthz",
            "query_string": b"",
            "headers": [],
            "client": ("127.0.0.1", 1),
            "server": ("127.0.0.1", 8765),
        },
    )
    assert status == 200
    assert json.loads(body)["status"] == "ok"

    # MCP endpoint without token is rejected by middleware (401)
    status, _, _ = await _call_asgi(
        app,
        {
            "type": "http",
            "http_version": "1.1",
            "method": "POST",
            "scheme": "http",
            "path": "/custom",
            "raw_path": b"/custom",
            "query_string": b"",
            "headers": [],
            "client": ("127.0.0.1", 1),
            "server": ("127.0.0.1", 8765),
        },
    )
    assert status == 401

    # Starlette lifespan drives session_manager.run() cleanly
    async with app.router.lifespan_context(app):
        pass


def test_cli_serve_http_flags_override_env(monkeypatch):
    seen: list[HttpServerConfig] = []
    monkeypatch.setattr(http_transport, "run_http", lambda cfg: seen.append(cfg))
    monkeypatch.setenv("MATHEMATICA_HTTP_PORT", "8001")
    monkeypatch.setenv("MATHEMATICA_PROFILE", "lean")
    monkeypatch.setenv("MATHEMATICA_PREWARM", "1")

    argv = [
        "mathematica-mcp-full",
        "serve-http",
        "--port",
        "9123",
        "--stateless",
        "--json-response",
        "--no-prewarm",
        "--session-idle-timeout",
        "0",
        "--profile",
        "classic",
    ]
    monkeypatch.setattr(sys, "argv", argv)
    assert cli.main_cli() == 0
    assert len(seen) == 1
    cfg = seen[0]
    assert cfg.port == 9123
    assert cfg.stateless is True
    assert cfg.json_response is True
    assert cfg.session_idle_timeout is None
    assert os.environ["MATHEMATICA_PROFILE"] == "classic"
    assert os.environ["MATHEMATICA_PREWARM"] == "0"
    assert os.environ["MATHEMATICA_PREWARM"] == "0"


def test_cli_global_profile_preserved_for_serve_http(monkeypatch):
    seen: list[HttpServerConfig] = []
    monkeypatch.setattr(http_transport, "run_http", lambda cfg: seen.append(cfg))
    monkeypatch.delenv("MATHEMATICA_PROFILE", raising=False)
    monkeypatch.setenv("MATHEMATICA_PREWARM", "1")
    monkeypatch.setattr(sys, "argv", ["prog", "--profile", "math", "serve-http", "--port", "0"])
    assert cli.main_cli() == 0
    assert seen[0].port == 0
    assert os.environ["MATHEMATICA_PROFILE"] == "math"


def test_cli_invalid_http_config_returns_2_without_running(monkeypatch):
    called = MagicMock()
    monkeypatch.setattr(http_transport, "run_http", called)
    monkeypatch.setattr(sys, "argv", ["prog", "serve-http", "--host", "0.0.0.0", "--port", "9123"])
    assert cli.main_cli() == 2
    called.assert_not_called()


def test_main_py_dispatches_args_vs_no_args(monkeypatch):
    fake_cli = types.ModuleType("mathematica_mcp.cli")
    fake_main_cli = MagicMock(return_value=0)
    fake_cli.main_cli = fake_main_cli  # type: ignore[attr-defined]
    fake_server = types.ModuleType("mathematica_mcp.server")
    fake_main = MagicMock()
    fake_server.main = fake_main  # type: ignore[attr-defined]

    monkeypatch.setitem(sys.modules, "mathematica_mcp.cli", fake_cli)
    monkeypatch.setitem(sys.modules, "mathematica_mcp.server", fake_server)

    monkeypatch.setattr(sys, "argv", ["python", "serve-http", "--port", "8765"])
    with pytest.raises(SystemExit) as exc:
        runpy.run_module("mathematica_mcp.__main__", run_name="__main__")
    assert exc.value.code == 0
    fake_main_cli.assert_called_once()
    fake_main.assert_not_called()

    fake_main_cli.reset_mock()
    monkeypatch.setattr(sys, "argv", ["python"])
    runpy.run_module("mathematica_mcp.__main__", run_name="__main__")
    fake_main.assert_called_once()
    fake_main_cli.assert_not_called()


def test_server_main_transport_env_dispatch(monkeypatch):
    from mathematica_mcp import server, session

    run_http_calls: list[HttpServerConfig] = []
    monkeypatch.setattr(http_transport, "run_http", lambda cfg: run_http_calls.append(cfg))
    fake_mcp = MagicMock()
    monkeypatch.setattr(server, "mcp", fake_mcp)
    prewarm = MagicMock()
    monkeypatch.setattr(session, "prewarm_kernel", prewarm)

    monkeypatch.setenv("MATHEMATICA_TRANSPORT", "http")
    monkeypatch.setenv("MATHEMATICA_HTTP_PORT", "8899")
    server.main()
    assert len(run_http_calls) == 1 and run_http_calls[0].port == 8899
    fake_mcp.run.assert_not_called()
    prewarm.assert_not_called()

    monkeypatch.delenv("MATHEMATICA_TRANSPORT")
    monkeypatch.delenv("MATHEMATICA_HTTP_PORT")
    server.main()
    fake_mcp.run.assert_called_once_with()
    prewarm.assert_called_once()

    monkeypatch.setenv("MATHEMATICA_TRANSPORT", "websocket")
    with pytest.raises(ValueError, match="MATHEMATICA_TRANSPORT"):
        server.main()


def test_run_http_suppresses_residual_keyboard_interrupt(monkeypatch):
    import anyio
    import uvicorn

    from mathematica_mcp import session

    fake_app = MagicMock()
    monkeypatch.setattr(http_transport, "build_http_app", lambda cfg, *, server=None: fake_app)
    monkeypatch.setattr(session, "prewarm_kernel", lambda: None)
    fake_server = types.SimpleNamespace(serve=MagicMock())
    monkeypatch.setattr(uvicorn, "Config", lambda *a, **kw: MagicMock())
    monkeypatch.setattr(uvicorn, "Server", lambda cfg: fake_server)
    monkeypatch.setattr(anyio, "run", MagicMock(side_effect=KeyboardInterrupt))

    # Should return normally (exit 0 path), not propagate KeyboardInterrupt.
    http_transport.run_http(HttpServerConfig(port=0))


def test_graceful_capture_signals_restores_without_reraising(monkeypatch):
    import signal

    original = {sig: signal.getsignal(sig) for sig in http_transport._HANDLED_SIGNALS}
    captured: list[int] = []
    server = types.SimpleNamespace(
        handle_exit=lambda sig, frame: captured.append(int(sig)),
        should_exit=False,
    )
    with http_transport._graceful_capture_signals(server):
        # Invoke handler directly to simulate Ctrl+C / Ctrl+Break arrival.
        for sig in http_transport._HANDLED_SIGNALS:
            current = signal.getsignal(sig)
            current(sig, None)
            server.should_exit = True
    assert captured and server.should_exit is True
    assert {sig: signal.getsignal(sig) for sig in http_transport._HANDLED_SIGNALS} == original


def test_python_dash_m_cli_module_entrypoint():
    import os
    import subprocess
    import sys

    env = dict(os.environ, PYTHONIOENCODING="utf-8", PYTHONUTF8="1")
    proc = subprocess.run(
        [sys.executable, "-m", "mathematica_mcp.cli", "serve-http", "--help"],
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        env=env,
        timeout=30,
    )
    assert proc.returncode == 0, proc.stderr
    assert "--host" in proc.stdout and "--port" in proc.stdout
