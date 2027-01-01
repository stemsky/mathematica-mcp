"""Offline lean call/transport regressions for per-Input notebook folding."""

from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path
from unittest.mock import AsyncMock, Mock

import pytest

from mathematica_mcp import server as srv

REPO = Path(__file__).resolve().parents[1]
NOTEBOOK = "NotebookObject[FrontEndObject[fe], 41]"
INPUT = "CellObject[NotebookObject[FrontEndObject[fe], 41], 2]"
DELTA = {"notebook": NOTEBOOK, "cell_count": 3, "kernel_busy": False}
FOLD_EVAL = "execute_code_notebook_fold_input"


@pytest.mark.parametrize(("action", "cell_open"), [("fold", False), ("unfold", True)])
async def test_fold_actions_use_exact_cell_id_and_scope(monkeypatch, action, cell_open):
    # The ID is the opaque `id` from cells(action='list'), not its numeric `cell_id`.
    listing = {"cells": [{"id": INPUT, "cell_id": 123, "style": "Input"}]}
    receipt = {"success": True, "cell_id": INPUT, "cell_open": cell_open, "state_delta": DELTA}
    addon = AsyncMock(side_effect=[listing, receipt])
    monkeypatch.setattr(srv, "_addon_result", addon)

    cell = json.loads(await srv.cells(action="list", notebook=NOTEBOOK, session_id="scratch"))["cells"][0]
    out = json.loads(await srv.edit_cells(action, cell_id=cell["id"], notebook=NOTEBOOK, session_id="scratch"))

    assert out == receipt
    assert addon.await_count == 2
    addon.assert_awaited_with(
        "set_cell_open", {"cell_id": INPUT, "notebook": NOTEBOOK, "session_id": "scratch", "cell_open": cell_open}
    )


@pytest.mark.parametrize("cell_id", [None, "", " \r\n\t"])
async def test_fold_requires_a_nonblank_cell_id_without_contacting_addon(monkeypatch, cell_id):
    addon = AsyncMock()
    monkeypatch.setattr(srv, "_addon_result", addon)
    for action in ("fold", "unfold"):
        assert json.loads(await srv.edit_cells(action, cell_id=cell_id)) == {
            "success": False,
            "error": f"{action} requires cell_id",
        }
    addon.assert_not_awaited()


@pytest.mark.parametrize(
    "error", ["Invalid cell ID", "Only Input cells can be folded or unfolded", "No notebook found"]
)
async def test_fold_never_retries_target_errors(monkeypatch, error):
    receipt = {"success": False, "error": f"Mathematica error: {error}"}
    addon = AsyncMock(return_value=receipt)
    monkeypatch.setattr(srv, "_addon_result", addon)

    assert json.loads(await srv.edit_cells("fold", cell_id=INPUT)) == receipt
    addon.assert_awaited_once()


async def test_fold_requires_readback_and_reports_old_addon(monkeypatch):
    addon = AsyncMock(
        side_effect=[
            {"success": True, "cell_open": True},
            {"success": False, "error": "Mathematica error: Unknown command: set_cell_open"},
        ]
    )
    monkeypatch.setattr(srv, "_addon_result", addon)

    unconfirmed = json.loads(await srv.edit_cells("fold", cell_id=INPUT))
    assert unconfirmed["success"] is False
    assert "did not confirm" in unconfirmed["error"]
    stale = json.loads(await srv.edit_cells("fold", cell_id=INPUT))
    assert stale["success"] is False and stale["addon_outdated"] is True
    assert "reconnect the MCP client" in stale["addon_hint"]
    assert addon.await_count == 2


async def test_opt_in_kernel_evaluation_and_default_wire_compatibility(monkeypatch):
    monkeypatch.setattr(srv, "_LEAN_RESPONSE_DETAIL", "compact")
    base = {"success": True, "cell_id": INPUT, "notebook_id": NOTEBOOK}
    addon = AsyncMock(side_effect=[{**base, "input_folded": True, "state_delta": DELTA}, base, base])
    monkeypatch.setattr(srv, "_addon_result", addon)
    expected = {
        "code": "1+1",
        "max_wait": 30,
        "mode": "kernel",
        "session_id": "scratch",
        "isolate_context": False,
        "sync": "none",
        "sync_wait": 2,
        "timeout": 6,
    }

    opts = {"code": "1+1", "target": "notebook", "notebook": NOTEBOOK, "session_id": "scratch", "timeout": 6}
    folded = json.loads(await srv.evaluate(**opts, fold_input=True))
    assert folded["status"] == "executed_in_notebook"
    assert folded["input_folded"] is True and folded["evaluation_complete"] is True
    assert folded["cell_id"] == INPUT and folded["state_delta"] == DELTA
    assert "fold_note" not in folded
    addon.assert_awaited_once_with(FOLD_EVAL, {**expected, "fold_input": True, "notebook": NOTEBOOK}, timeout=16.0)

    # Scope reset in the same task, and both default and explicit false use the
    # precise legacy parameters, including the legacy handling of notebook=.
    for option in ({}, {"fold_input": False}):
        default = json.loads(await srv.evaluate(**opts, **option))
        assert default == {key: value for key, value in folded.items() if key not in {"input_folded", "state_delta"}}
        addon.assert_awaited_with("execute_code_notebook", expected, timeout=16.0)


@pytest.mark.parametrize(
    ("opts", "expected_error"),
    [
        ({"target": "kernel"}, "target='notebook'"),
        ({"target": "cell"}, "target='notebook'"),
        ({"target": "selection"}, "target='notebook'"),
        ({"dry_run": True}, "cannot be combined"),
        ({"file": "script.wl"}, "cannot be combined"),
        ({"cell_id": INPUT}, "cannot be combined"),
        ({"cursor": "page"}, "cannot be combined"),
        ({"code": None}, "non-empty code"),
        ({"code": " \n"}, "non-empty code"),
    ],
)
async def test_incompatible_opt_in_fails_before_any_route(monkeypatch, opts, expected_error):
    def unexpected_route(*_args, **_kwargs):
        pytest.fail("incompatible folding arguments should not reach any route")

    for name in ("_addon_result", "execute_code", "evaluate_cell", "evaluate_selection", "run_script", "check_syntax"):
        monkeypatch.setattr(srv, name, unexpected_route)
    args = {"code": "1+1", "target": "notebook", **opts}
    result = json.loads(await srv.evaluate(**args, fold_input=True))
    assert result["success"] is False and expected_error in result["error"]


async def test_interactive_pending_keeps_frontend_route_and_only_one_dispatch(monkeypatch):
    monkeypatch.setattr(srv, "_LEAN_RESPONSE_DETAIL", "compact")
    addon = AsyncMock(
        return_value={
            "success": True,
            "notebook_id": NOTEBOOK,
            "cell_id": INPUT,
            "status": "evaluation_pending",
            "evaluation_complete": False,
            # Never promote a contradictory receipt to a confirmed fold.
            "input_folded": True,
            "fold_note": "After evaluation, use edit_cells(action='fold', cell_id=...).",
        }
    )
    monkeypatch.setattr(srv, "_addon_result", addon)
    out = json.loads(await srv.evaluate("Manipulate[n, {n, 1, 2}]", "notebook", fold_input=True))

    assert out["status"] == "evaluation_pending" and out["evaluation_complete"] is False
    assert out["executed_mode"] == "frontend" and "auto_routed" in out
    assert out["input_folded"] is False and "edit_cells" in out["fold_note"]
    assert out["cell_id"] == INPUT and "next_step" in out
    addon.assert_awaited_once()
    command, params = addon.await_args.args
    assert command == FOLD_EVAL and params["fold_input"] is True and params["mode"] == "frontend"
    assert "notebook" not in params


@pytest.mark.parametrize(
    ("reply", "status", "note"),
    [
        ({"success": True}, "executed_in_notebook", "not confirmed"),
        ({"success": False, "error": "No notebook found"}, "notebook_error", "not confirmed"),
        ({"success": False, "error": "connection lost"}, "notebook_error", "not confirmed"),
        (
            {"success": False, "error": f"Mathematica error: Unknown command: {FOLD_EVAL}"},
            "notebook_error",
            "evaluation was not dispatched",
        ),
        (
            {"success": False, "timed_out": True, "timing_ms": 1000, "fold_note": "Evaluation timed out"},
            "timeout",
            "timed out",
        ),
    ],
)
async def test_unconfirmed_opt_in_does_not_retry_or_change_evaluation_status(monkeypatch, reply, status, note):
    addon = AsyncMock(return_value=reply)
    kernel = Mock(side_effect=AssertionError("must not fall back to another kernel"))
    monkeypatch.setattr(srv, "_addon_result", addon)
    monkeypatch.setattr(srv, "execute_in_kernel", kernel)
    out = json.loads(await srv.evaluate("1+1", "notebook", notebook=NOTEBOOK, fold_input=True))

    assert out["status"] == status and out["input_folded"] is False
    assert note in out["fold_note"]
    if "Unknown command" in reply.get("error", ""):
        assert out["addon_outdated"] is True and "reconnect the MCP client" in out["addon_hint"]
    addon.assert_awaited_once()
    assert addon.await_args.args[0] == FOLD_EVAL
    kernel.assert_not_called()


_SDK_SCRIPT = """
import asyncio
import json
import os
from mathematica_mcp import server

async def probe():
    seen = []

    async def fake_addon(command, params, timeout=None):
        seen.append([command, params])
        return {"success": True, "cell_open": params.get("cell_open"), "input_folded": params.get("fold_input")}

    server._addon_result = fake_addon
    tools = {tool.name: tool.model_dump(by_alias=True) for tool in await server.mcp.list_tools()}
    if os.environ["MATHEMATICA_PROFILE"] == "lean":
        await server.mcp.call_tool("edit_cells", {"action": "fold", "cell_id": "CellObject[42]"})
        await server.mcp.call_tool("edit_cells", {"action": "unfold", "cell_id": "CellObject[42]"})
        await server.mcp.call_tool("evaluate", {"target": "notebook", "code": "1+1", "fold_input": True})
        return {"count": len(tools), "edit": tools["edit_cells"], "eval": tools["evaluate"], "seen": seen}
    return {"eval": tools["execute_code"], "has_new_tool": "set_cell_open" in tools}

print(json.dumps(asyncio.run(probe())))
"""


@pytest.mark.parametrize("profile", ["lean", "classic"])
def test_registered_sdk_folding_schema_and_validation(profile):
    env = {key: value for key, value in os.environ.items() if not key.startswith("MATHEMATICA_")}
    env.update(
        {
            "MATHEMATICA_PROFILE": profile,
            "MATHEMATICA_ROUTING_MEMORY": "off",
            "MATHEMATICA_PREWARM": "0",
            "PYTHONPATH": str(REPO / "src"),
        }
    )
    proc = subprocess.run(
        [sys.executable, "-c", _SDK_SCRIPT], cwd=REPO, env=env, capture_output=True, text=True, check=True
    )
    result = json.loads(proc.stdout)
    props = result["eval"]["inputSchema"]["properties"]
    if profile == "classic":
        assert "fold_input" not in props and result["has_new_tool"] is False
    else:
        assert result["count"] == 12
        enum = result["edit"]["inputSchema"]["properties"]["action"]["enum"]
        assert set(enum) == {"write", "delete", "fold", "unfold"}
        assert props["fold_input"]["type"] == "boolean" and props["fold_input"]["default"] is False
        assert 'target="notebook"' in result["eval"]["description"]
        assert [name for name, _ in result["seen"]] == ["set_cell_open", "set_cell_open", FOLD_EVAL]
        assert [params["cell_open"] for _, params in result["seen"][:2]] == [False, True]
        assert result["seen"][2][1]["fold_input"] is True
