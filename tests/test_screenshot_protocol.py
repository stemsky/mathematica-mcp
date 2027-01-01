"""Screenshot MCP responses through a real SDK client/server, entirely offline."""

import base64
import json
from collections import OrderedDict
from contextlib import asynccontextmanager
from types import SimpleNamespace
from unittest.mock import AsyncMock
from uuid import UUID

import anyio
import pytest
from mcp.client.session import ClientSession
from mcp.shared.memory import create_client_server_memory_streams
from starlette.testclient import TestClient

from mathematica_mcp import cache
from mathematica_mcp import server as srv
from mathematica_mcp.config import FeatureFlags
from mathematica_mcp.http_transport import HttpServerConfig, build_http_app
from mathematica_mcp.mcp_compat import Image, MCPServer

_EMBEDDED_SCREENSHOT_HEADER = {"X-Mathematica-MCP-Screenshot-Format": "embedded-resource"}


def _registered_server(monkeypatch, profile="lean"):
    mcp = MCPServer("screenshot-regression")
    monkeypatch.setattr(srv, "mcp", mcp)
    monkeypatch.setattr(srv, "FEATURES", FeatureFlags.from_env(profile))
    srv._register_core_tools()
    return mcp


@asynccontextmanager
async def _client(monkeypatch, profile="lean", *, server=None):
    mcp = _registered_server(monkeypatch, profile) if server is None else server

    # Use the registered SDK tools and protocol handler without listeners or
    # the application lifespan. SDK 1 and 2 name the low-level server differently.
    lowlevel = getattr(mcp, "_lowlevel_server", None) or mcp._mcp_server
    async with (
        create_client_server_memory_streams() as (client_streams, server_streams),
        anyio.create_task_group() as tasks,
    ):
        tasks.start_soon(lowlevel.run, *server_streams, lowlevel.create_initialization_options())
        try:
            async with ClientSession(*client_streams) as client:
                with anyio.fail_after(5):
                    await client.initialize()
                    yield client
        finally:
            tasks.cancel_scope.cancel()


async def _wire_result(client, name, arguments):
    result = await client.call_tool(name, arguments)
    return json.loads(result.model_dump_json(by_alias=True, exclude_none=True))


@pytest.mark.parametrize(
    ("scope", "args", "expected_command"),
    [
        ("notebook", {"notebook": "nb"}, "screenshot_notebook"),
        ("cell", {"cell_id": "CellObject[100, 101]"}, "screenshot_cell"),
        ("expression", {"expression": "Graphics[Circle[]]"}, "rasterize_expression"),
    ],
)
async def test_lean_screenshot_sends_mixed_content_and_metadata(
    monkeypatch, tmp_path, tiny_png, scope, args, expected_command
):
    png = tiny_png()
    path = tmp_path / "screenshot.png"
    path.write_bytes(png)
    addon = AsyncMock(return_value={"path": str(path), "width": 999, "height": 999})
    monkeypatch.setattr(srv, "_addon_result", addon)

    async with _client(monkeypatch) as client:
        result = await _wire_result(client, "screenshot", {"scope": scope, **args})

    assert not result["isError"]
    image, text = result["content"]
    assert image == {"type": "image", "mimeType": "image/png", "data": base64.b64encode(png).decode("ascii")}
    assert text == {"type": "text", "text": f"PNG screenshot: 2 x 1 pixels, {len(png)} bytes."}
    assert result["structuredContent"] == {"mimeType": "image/png", "width": 2, "height": 1, "byteCount": len(png)}
    assert not path.exists()
    assert addon.await_count == 1
    command, params = addon.await_args.args
    assert command == expected_command
    assert all(params[key] == value for key, value in args.items())


@pytest.mark.parametrize(
    ("args", "addon_error", "expected"),
    [
        ({"scope": "cell"}, None, "scope=cell requires cell_id"),
        ({"scope": "cell", "cell_id": "bad"}, "Mathematica error: Invalid cell ID", "Invalid cell ID"),
        ({"scope": "expression"}, None, "scope=expression requires expression"),
        (
            {"scope": "expression", "expression": "Plot["},
            "Mathematica error: Failed to evaluate expression",
            "Failed to evaluate expression. Check its Wolfram Language syntax",
        ),
        ({"scope": "notebook"}, "Mathematica error: No notebook found", "No notebook found. Open or select"),
        ({"scope": "notebook"}, "Failed with /private/screenshot.png", "Screenshot capture failed"),
    ],
)
async def test_screenshot_errors_are_explicit_and_do_not_leak(monkeypatch, args, addon_error, expected):
    addon = AsyncMock(return_value={"success": False, "error": addon_error})
    monkeypatch.setattr(srv, "_addon_result", addon)

    async with _client(monkeypatch) as client:
        result = await _wire_result(client, "screenshot", args)

    assert result["isError"] is True
    assert "structuredContent" not in result
    (error,) = result["content"]
    assert error["type"] == "text" and expected in error["text"]
    assert "/private/screenshot.png" not in error["text"]
    if args["scope"] == "cell":
        assert "exact id from cells(action='list')" in error["text"]
    assert addon.await_count == int(addon_error is not None)


async def test_failed_capture_is_not_cached_and_success_metadata_survives_hit(monkeypatch, tmp_path, tiny_png):
    path = tmp_path / "retry.png"
    png = tiny_png()
    path.write_bytes(png[:12])
    addon = AsyncMock(return_value={"path": str(path)})
    monkeypatch.setattr(srv, "_addon_result", addon)
    monkeypatch.setattr(cache, "_screenshot_cache", OrderedDict())
    args = {"notebook": "pinned", "cache": True}

    async with _client(monkeypatch) as client:
        failed = await _wire_result(client, "screenshot", args)
        assert failed["isError"] is True
        assert "Invalid or corrupt PNG" in failed["content"][0]["text"]
        assert not path.exists()

        path.write_bytes(png)
        fresh = await _wire_result(client, "screenshot", args)
        cached = await _wire_result(client, "screenshot", args)

    assert not fresh["isError"]
    assert fresh == cached
    assert addon.await_count == 2


async def test_classic_screenshot_still_only_sends_the_original_image(monkeypatch, tmp_path, tiny_png):
    png = tiny_png()
    path = tmp_path / "classic.png"
    path.write_bytes(png)
    monkeypatch.setattr(srv, "_addon_result", AsyncMock(return_value={"path": str(path)}))

    async with _client(monkeypatch, profile="classic") as client:
        result = await _wire_result(client, "screenshot_notebook", {})

    assert not result["isError"]
    assert "structuredContent" not in result
    assert result["content"] == [{"type": "image", "mimeType": "image/png", "data": base64.b64encode(png).decode()}]


def _http_result(response, request_id):
    assert response.status_code == 200, response.text
    if response.headers["content-type"].startswith("text/event-stream"):
        messages = (
            json.loads(line[5:]) for line in response.text.splitlines() if line.startswith("data:") and line[5:].strip()
        )
        message = next(msg for msg in messages if msg.get("id") == request_id)
    else:
        message = response.json()
    assert message["id"] == request_id and "result" in message, message
    return message["result"]


def _assert_embedded_png(result, baseline):
    resource_block = result["content"][0]
    image, *other_blocks = baseline["content"]
    assert image["type"] == "image"
    assert resource_block["type"] == "resource"
    assert result == {**baseline, "content": [resource_block, *other_blocks]}
    uri = resource_block["resource"]["uri"]
    assert resource_block == {
        "type": "resource",
        "resource": {"uri": UUID(uri).urn, "mimeType": "image/png", "blob": image["data"]},
    }
    assert json.dumps(result).count(image["data"]) == 1
    return uri


@pytest.mark.parametrize(
    ("json_response", "with_middleware"),
    [(False, True), (True, True), (True, False)],
    ids=["sse", "json", "no-sdk2-middleware"],
)
def test_google_format_is_request_local_in_stateful_http(monkeypatch, tiny_png, json_response, with_middleware):
    mcp = _registered_server(monkeypatch)
    if not hasattr(mcp, "middleware"):
        pytest.skip("The app configuration here uses the SDK 2 Streamable HTTP API.")
    if not with_middleware:
        mcp.middleware.remove(srv._lean_text_content_middleware)
    png = tiny_png()
    capture = AsyncMock(return_value=Image(data=png, format="png"))
    monkeypatch.setattr(srv, "screenshot_notebook", capture)
    monkeypatch.setattr(cache, "_screenshot_cache", OrderedDict())
    normal_status = AsyncMock(return_value=json.dumps({"connection_mode": "kernel_only", "kernel_version": 15.0}))
    probe_payload = {"success": True, "stage": "complete", "pong": True, "protocol_version": 4}
    probe_ping = AsyncMock(return_value=probe_payload)
    monkeypatch.setattr(srv, "get_mathematica_status", normal_status)
    monkeypatch.setattr(srv, "get_addon_connection", lambda: SimpleNamespace(probe_ping=probe_ping))
    app = build_http_app(HttpServerConfig(json_response=json_response), server=mcp)
    headers = {"Accept": "application/json, text/event-stream"}
    google = {"X-Mathematica-MCP-Result-Format": "text-content"}
    embedded_google = {**google, **_EMBEDDED_SCREENSHOT_HEADER}
    wrong_format = {"X-Mathematica-MCP-Result-Format": "structured"}
    with TestClient(app, base_url="http://127.0.0.1:8765") as client:

        def request(request_id, method, params=None, extra_headers=None):
            body = {"jsonrpc": "2.0", "method": method, "params": params or {}}
            if request_id is not None:
                body["id"] = request_id
            return client.post("/mcp", headers={**headers, **(extra_headers or {})}, json=body)

        initialized = request(
            1,
            "initialize",
            {
                "protocolVersion": "2025-11-25",
                "capabilities": {},
                "clientInfo": {"name": "offline-test", "version": "1"},
            },
            embedded_google,
        )
        headers["MCP-Protocol-Version"] = _http_result(initialized, 1)["protocolVersion"]
        assert headers["MCP-Protocol-Version"] == "2025-11-25"
        headers["Mcp-Session-Id"] = initialized.headers["Mcp-Session-Id"]
        assert request(None, "notifications/initialized").status_code == 202

        def call(request_id, name, args=None, extra_headers=None):
            response = request(request_id, "tools/call", {"name": name, "arguments": args or {}}, extra_headers)
            expected_type = "application/json" if json_response else "text/event-stream"
            assert response.headers["content-type"].startswith(expected_type)
            return _http_result(response, request_id)

        tools = _http_result(request(2, "tools/list"), 2)["tools"]
        google_tools = _http_result(request(3, "tools/list", extra_headers=embedded_google), 3)["tools"]
        assert len(tools) == 12
        assert [tool["name"] for tool in tools if "outputSchema" not in tool] == ["screenshot"]
        screenshot_tool = next(tool for tool in tools if tool["name"] == "screenshot")
        assert "ctx" not in screenshot_tool["inputSchema"]["properties"]
        status_tool = next(tool for tool in tools if tool["name"] == "status")
        probe_field = status_tool["inputSchema"]["properties"]["probe"]
        assert probe_field["type"] == "boolean" and probe_field["default"] is False
        assert "probe" not in status_tool["inputSchema"].get("required", [])
        expected_tools = [{k: v for k, v in tool.items() if k != "outputSchema"} for tool in tools]
        assert google_tools == (expected_tools if with_middleware else tools)
        assert _http_result(request(4, "tools/list"), 4)["tools"] == tools

        # All variants share one capture. The marker on initialize and on
        # each successful call must not bleed into the next request or cache.
        screenshot_args = {"notebook": "test-pinned-notebook", "cache": True}
        default = call(5, "screenshot", screenshot_args)
        opted_in = call(6, "screenshot", screenshot_args, google)
        assert call(7, "screenshot", screenshot_args, wrong_format) == call(8, "screenshot", screenshot_args) == default
        assert default["isError"] is opted_in["isError"] is False
        image, summary = default["content"]
        assert image == {"type": "image", "mimeType": "image/png", "data": base64.b64encode(png).decode()}
        assert summary == {"type": "text", "text": f"PNG screenshot: 2 x 1 pixels, {len(png)} bytes."}
        assert default["structuredContent"] == {"mimeType": "image/png", "width": 2, "height": 1, "byteCount": len(png)}
        google_image, google_summary, metadata = opted_in["content"]
        assert (google_image, google_summary) == (image, summary)
        assert metadata["type"] == "text" and json.loads(metadata["text"]) == default["structuredContent"]
        assert "structuredContent" not in opted_in
        first = _assert_embedded_png(call(20, "screenshot", screenshot_args, _EMBEDDED_SCREENSHOT_HEADER), default)
        second = _assert_embedded_png(call(21, "screenshot", screenshot_args, embedded_google), opted_in)
        assert first != second
        assert call(22, "screenshot", screenshot_args, {"X-Mathematica-MCP-Screenshot-Format": "other"}) == default
        assert call(23, "screenshot", screenshot_args) == default
        assert capture.await_count == 1

        guide = call(9, "guide")
        google_guide = call(10, "guide", extra_headers=embedded_google)
        (text,) = guide["content"]
        assert text["type"] == "text" and json.loads(text["text"])["topic"] == "workflow"
        assert guide["structuredContent"] == {"result": text["text"]}
        if with_middleware:
            guide = {k: v for k, v in guide.items() if k != "structuredContent"}
        assert google_guide == guide

        error = call(11, "screenshot", {"scope": "cell"})
        assert call(12, "screenshot", {"scope": "cell"}, embedded_google) == error
        assert error["isError"] is True and "structuredContent" not in error
        (error_text,) = error["content"]
        assert "scope=cell requires cell_id" in error_text["text"]
        typed_error = call(13, "guide", {"topic": "invalid"})
        assert typed_error["isError"] is True and call(14, "guide", {"topic": "invalid"}, google) == typed_error

        normal = call(15, "status")
        assert call(16, "status", {"probe": False}) == normal
        normal_payload = json.loads(normal["content"][0]["text"])
        assert normal_payload["connection_mode"] == "kernel_only" and normal_payload["features"]["profile"] == "lean"
        normal_google = call(17, "status", extra_headers=google)
        assert normal_google == (
            {k: v for k, v in normal.items() if k != "structuredContent"} if with_middleware else normal
        )
        probe = call(18, "status", {"probe": True})
        probe_google = call(19, "status", {"probe": True}, google)
        assert probe["isError"] is False
        (probe_text,) = probe["content"]
        assert probe_text["type"] == "text" and json.loads(probe_text["text"]) == probe_payload
        assert probe["structuredContent"] == {"result": probe_text["text"]}
        assert probe_google == (
            {k: v for k, v in probe.items() if k != "structuredContent"} if with_middleware else probe
        )
        assert normal_status.await_count == 3 and probe_ping.await_count == 2


def test_google_format_preserves_modern_protocol_envelope(monkeypatch):
    mcp = _registered_server(monkeypatch)
    if not hasattr(mcp, "middleware"):
        pytest.skip("The modern MCP protocol is handled by SDK 2.")
    app = build_http_app(HttpServerConfig(json_response=True), server=mcp)
    version = "2026-07-28"
    headers = {
        "Accept": "application/json",
        "MCP-Protocol-Version": version,
        "Mcp-Method": "tools/call",
        "Mcp-Name": "guide",
    }
    body = {
        "jsonrpc": "2.0",
        "id": 1,
        "method": "tools/call",
        "params": {
            "name": "guide",
            "_meta": {
                "io.modelcontextprotocol/protocolVersion": version,
                "io.modelcontextprotocol/clientCapabilities": {},
            },
        },
    }
    with TestClient(app, base_url="http://127.0.0.1:8765") as client:
        result = _http_result(client.post("/mcp", headers=headers, json=body), 1)
        headers["X-Mathematica-MCP-Result-Format"] = "text-content"
        google = _http_result(client.post("/mcp", headers=headers, json=body), 1)
    text = result["content"][0]["text"]
    assert result["structuredContent"] in (text, {"result": text})
    assert result["resultType"] == "complete" and "_meta" in result
    assert google == {k: v for k, v in result.items() if k != "structuredContent"}


@pytest.mark.parametrize(
    ("profile", "tool", "arguments"),
    [
        ("lean", "screenshot", {"scope": "cell", "cell_id": "CellObject[100, 101]"}),
        ("lean", "screenshot", {"scope": "expression", "expression": "Graphics[Circle[]]"}),
        ("classic", "screenshot_notebook", {}),
        ("classic", "screenshot_cell", {"cell_id": "CellObject[100, 101]"}),
        ("classic", "rasterize_expression", {"expression": "Graphics[Circle[]]"}),
    ],
    ids=["lean-cell", "lean-expression", "classic-notebook", "classic-cell", "classic-rasterize"],
)
def test_screenshot_format_is_scoped_on_the_modern_wire(monkeypatch, tmp_path, tiny_png, profile, tool, arguments):
    mcp = _registered_server(monkeypatch, profile)
    if not hasattr(mcp, "middleware"):
        pytest.skip("The modern MCP protocol is handled by SDK 2.")
    png = tiny_png()
    path = tmp_path / "synthetic-private-name.png"

    async def capture(_command, _arguments):
        path.write_bytes(png)
        return {"path": str(path)}

    addon = AsyncMock(side_effect=capture)
    monkeypatch.setattr(srv, "_addon_result", addon)
    token = "offline-test-token"
    app = build_http_app(HttpServerConfig(json_response=True, token=token), server=mcp)
    version = "2026-07-28"
    headers = {
        "Accept": "application/json",
        "MCP-Protocol-Version": version,
        "Mcp-Method": "tools/call",
        "Mcp-Name": tool,
        "X-Mathematica-MCP-Result-Format": "text-content",
    }
    body = {
        "jsonrpc": "2.0",
        "id": 1,
        "method": "tools/call",
        "params": {
            "name": tool,
            "arguments": arguments,
            "_meta": {
                "io.modelcontextprotocol/protocolVersion": version,
                "io.modelcontextprotocol/clientCapabilities": {},
            },
        },
    }
    with TestClient(app, base_url="http://127.0.0.1:8765") as client:
        marked = {**headers, **_EMBEDDED_SCREENSHOT_HEADER}
        assert client.post("/mcp", headers=marked, json=body).status_code == 401
        addon.assert_not_awaited()
        headers["Authorization"] = f"Bearer {token}"
        legacy = _http_result(client.post("/mcp", headers=headers, json=body), 1)
        result = _http_result(client.post("/mcp", headers={**headers, **_EMBEDDED_SCREENSHOT_HEADER}, json=body), 1)

    assert not result["isError"] and result["resultType"] == "complete"
    assert not path.exists() and addon.await_count == 2
    image = {"type": "image", "mimeType": "image/png", "data": base64.b64encode(png).decode("ascii")}
    assert legacy["content"][0] == image
    if profile == "classic":
        assert result == legacy and result["content"] == [image]
    else:
        _assert_embedded_png(result, legacy)

        async def call_without_http():
            # Run the same SDK server over its request-less protocol streams
            # after a marked HTTP call, as used by the stdio transport.
            async with _client(monkeypatch, server=mcp) as client:
                return await _wire_result(client, tool, arguments)

        stdio = anyio.run(call_without_http)
        assert not stdio["isError"] and stdio["content"] == legacy["content"][:-1]
        assert stdio["structuredContent"] == json.loads(legacy["content"][-1]["text"])


@pytest.mark.parametrize(("structured", "redundant"), [("{}", True), ({"result": '{"more":true}'}, False)])
async def test_middleware_only_strips_equivalent_text(structured, redundant):
    original = {"content": [{"type": "text", "text": "{}"}], "structuredContent": structured}
    context = SimpleNamespace(
        method="tools/call",
        params={"name": "guide"},
        request=SimpleNamespace(headers={"x-mathematica-mcp-result-format": "text-content"}),
    )
    result = await srv._lean_text_content_middleware(context, AsyncMock(return_value=original))
    assert result["content"] == original["content"]
    assert ("structuredContent" not in result) is redundant
    assert original["structuredContent"] == structured
