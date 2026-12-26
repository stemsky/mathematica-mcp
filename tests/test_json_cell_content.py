"""Offline regressions for structured notebook-cell writes and reads."""

import json
import os
import re
import subprocess
import sys
from pathlib import Path
from unittest.mock import AsyncMock

import pytest

from mathematica_mcp import server as srv
from mathematica_mcp.wl_scan import scan_clean

REPO = Path(__file__).resolve().parents[1]
RAW_INLINE = 'Cell[BoxData["x^2"], "InlineFormula"]'
RAW_CELL = f'Cell[TextData[{{"Start ", {RAW_INLINE}}}], "Section", CellID -> 123]'
SEGMENTS = [
    '字面文本 "带引号"\n\\',
    {"text": " formula: "},
    {"type": "text", "text": ""},
    {"formula": "Integrate[x^2, x]"},
    {"type": "formula", "code": "x^2"},
    {"type": "formula", "content": "1 + 2", "evaluate": True},
    {"code": "f[x_] := x^2"},
    {"type": "code", "code": "x^2"},
    {"raw": RAW_INLINE},
    {"type": "raw", "expr": RAW_INLINE},
]


@pytest.mark.parametrize("tool_name", ["write_cell", "edit_cells"])
@pytest.mark.parametrize(
    ("content", "style", "expected_style"),
    [
        pytest.param("x^2", None, "Input", id="string"),
        pytest.param("x^2", "InlineFormula", "InlineFormula", id="inline-string"),
        pytest.param(SEGMENTS, None, "Text", id="array"),
        pytest.param([""], None, "Text", id="empty-string-segment"),
        pytest.param({"segments": SEGMENTS}, None, "Text", id="segments-object"),
        pytest.param({"segments": SEGMENTS}, "Section", "Section", id="explicit-style"),
        pytest.param({"formula": "x^2"}, None, "InlineFormula", id="single-formula"),
        pytest.param({"code": "f[x_] := x^2"}, None, "InlineFormula", id="single-code"),
        pytest.param({"raw": RAW_CELL}, None, None, id="raw-uses-own-style"),
        pytest.param({"type": "raw", "expr": RAW_CELL}, "Text", "Text", id="raw-style-override"),
    ],
)
async def test_write_tools_forward_content_and_style(monkeypatch, tool_name, content, style, expected_style):
    result = {"written": True, "cell_id_numeric": 123, "position": "Before"}
    addon = AsyncMock(return_value=result)
    monkeypatch.setattr(srv, "_addon_result", addon)
    tool = getattr(srv, tool_name)
    kwargs = {"action": "write"} if tool_name == "edit_cells" else {}
    if style is not None:
        kwargs["style"] = style

    response = await tool(content=content, notebook="nb", session_id="session", position="Before", **kwargs)

    assert json.loads(response) == result
    addon.assert_awaited_once_with(
        "write_cell",
        {
            "notebook": "nb",
            "content": content,
            "style": expected_style,
            "position": "Before",
            "session_id": "session",
            "sync": "none",
            "sync_wait": 2,
        },
    )


@pytest.mark.parametrize("with_null", [False, True], ids=["omitted", "null"])
async def test_edit_cells_write_requires_content(monkeypatch, with_null):
    addon = AsyncMock()
    monkeypatch.setattr(srv, "_addon_result", addon)
    kwargs = {"content": None} if with_null else {}

    assert json.loads(await srv.edit_cells(action="write", **kwargs)) == {
        "success": False,
        "error": "write requires content",
    }
    addon.assert_not_awaited()


@pytest.mark.parametrize("content", [[], {"segments": []}])
async def test_empty_segment_errors_are_returned_from_addon(monkeypatch, content):
    error = {"success": False, "written": False, "error": "content segments must not be empty"}
    addon = AsyncMock(return_value=error)
    monkeypatch.setattr(srv, "_addon_result", addon)

    assert json.loads(await srv.edit_cells(action="write", content=content)) == error
    assert addon.await_args.args[1]["content"] == content


_SDK_SCRIPT = """
import asyncio
import json
import sys
from mathematica_mcp import server

async def probe():
    name, contents_json = sys.argv[1:]
    seen = []

    async def fake_addon(command, params):
        assert command == "write_cell"
        seen.append([params["content"], params["style"]])
        return {"written": True}

    server._addon_result = fake_addon
    tools = await server.mcp.list_tools()
    tool = next(tool for tool in tools if tool.name == name)
    for content in json.loads(contents_json):
        args = {"content": content}
        if name == "edit_cells":
            args["action"] = "write"
        await server.mcp.call_tool(name, args)
    return {"tool": tool.model_dump(by_alias=True), "seen": seen}

print(json.dumps(asyncio.run(probe())))
"""


@pytest.mark.parametrize(("profile", "tool_name"), [("full", "write_cell"), ("lean", "edit_cells")])
def test_registered_tool_schema_and_sdk_argument_validation(profile, tool_name):
    env = {key: value for key, value in os.environ.items() if not key.startswith("MATHEMATICA_")}
    env.update({
        "MATHEMATICA_PROFILE": profile,
        "MATHEMATICA_ROUTING_MEMORY": "off",
        "MATHEMATICA_PREWARM": "0",
        "PYTHONPATH": str(REPO / "src"),
    })
    contents = ["[]", "{}", "null", SEGMENTS, [""], {"raw": RAW_CELL}]
    proc = subprocess.run(
        [sys.executable, "-c", _SDK_SCRIPT, tool_name, json.dumps(contents)],
        cwd=REPO,
        env=env,
        capture_output=True,
        text=True,
        check=True,
    )
    result = json.loads(proc.stdout)
    schema = result["tool"]["inputSchema"]
    allowed = {part["type"] for part in schema["properties"]["content"]["anyOf"]}
    assert {"string", "array", "object"} <= allowed
    assert ("content" in schema["required"]) == (tool_name == "write_cell")
    assert {"formula", "evaluate", "segments"} <= set(re.findall(r"[a-z]+", result["tool"]["description"]))
    expected_styles = ["Input", "Input", "Input", "Text", "Text", None]
    assert result["seen"] == [[value, style] for value, style in zip(contents, expected_styles, strict=True)]


async def test_readback_preserves_nested_cells_in_textdata(monkeypatch):
    prefix = 'TextData[{"引号", Cell[BoxData[SuperscriptBox["x", "2"]], "InlineFormula"], "'
    text_data = prefix + "tail " * 60 + '"}]'
    addon = AsyncMock(side_effect=[
        {"content": text_data, "style": "Text", "evaluatable": False},
        {"cells": [{"content_preview": text_data, "style": "Text"}]},
    ])
    monkeypatch.setattr(srv, "_addon_result", addon)

    assert srv._parse_cell_box_data(text_data) is None
    result = json.loads(await srv.get_cell_content("123"))
    assert result == {"content": text_data, "style": "Text", "evaluatable": False}
    preview = json.loads(await srv.get_cells())["cells"][0]["content_preview"]
    assert preview == text_data[:200]
    assert "InlineFormula" in preview


def test_addon_delimiters_are_balanced():
    source = (REPO / "addon" / "MathematicaMCP.wl").read_text(encoding="utf-8")
    scan = scan_clean(source)
    assert scan.ok, "unclosed Wolfram string or comment"

    closers = {")": "(", "]": "[", "}": "{", "|>": "<|"}
    stack: list[str] = []
    for token in re.finditer(r"<[|]|[|]>|[][(){}]", scan.cleaned):
        delimiter = token.group()
        if delimiter in closers:
            assert stack and stack.pop() == closers[delimiter], f"unmatched {delimiter} at {token.start()}"
        else:
            stack.append(delimiter)
    assert not stack, f"unclosed Wolfram delimiters: {stack}"


def test_addon_validates_before_notebook_resolution_and_write():
    source = (REPO / "addon" / "MathematicaMCP.wl").read_text(encoding="utf-8")
    write = source.split("cmdWriteCell[params_] :=", 1)[1].split("cmdDeleteCell[params_] :=", 1)[0]
    parts = source.split("writeCellText[segments_List", 1)[1].split("writeCellRawOptions[", 1)[0]

    assert 'writeCellError["content segments must not be empty"]' in parts
    assert "Cell[TextData[parts], style, CellID -> cellId]" in parts
    assert write.index("If[AssociationQ[cell], Return[cell]]") < write.index("resolveNotebook[") < write.index("NotebookWrite[")
    assert "writeCellHeldBoxes[HoldComplete[expr_]] := MakeBoxes[expr, StandardForm]" in source
    assert "writeCellGuard[parseHeldCode[code]]" in source
    assert "writeCellGuard[parseHeldCode[source]]" in source
    assert "inner = Replace[raw, Cell[c_, ___] :> c]" in source
    assert "extracted = Replace[content, Cell[c_, ___] :> c]" in source
