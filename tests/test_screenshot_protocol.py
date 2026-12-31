"""Screenshot MCP responses through a real SDK client/server, entirely offline."""

import base64
import json
from collections import OrderedDict
from contextlib import asynccontextmanager
from unittest.mock import AsyncMock

import anyio
import pytest
from mcp.client.session import ClientSession
from mcp.shared.memory import create_client_server_memory_streams

from mathematica_mcp import cache
from mathematica_mcp import server as srv
from mathematica_mcp.config import FeatureFlags
from mathematica_mcp.mcp_compat import MCPServer


@asynccontextmanager
async def _client(monkeypatch, profile="lean"):
    mcp = MCPServer("screenshot-regression")
    monkeypatch.setattr(srv, "mcp", mcp)
    monkeypatch.setattr(srv, "FEATURES", FeatureFlags.from_env(profile))
    srv._register_core_tools()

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
