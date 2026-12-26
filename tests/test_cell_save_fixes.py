"""Offline regressions for live-notebook cell content and saving."""

from __future__ import annotations

import json
import re
from pathlib import Path

import pytest

from mathematica_mcp import server as srv
from mathematica_mcp.notebook_parser import BoxDataParser

_ADDON = Path(__file__).resolve().parents[1] / "addon" / "MathematicaMCP.wl"
_BOX_DATA = r'  BoxData[RowBox[{"x", "=", "1", ";", "\n", "x", "+", "2"}]]'


def _addon_definition(name: str) -> str:
    source = _ADDON.read_text(encoding="utf-8")
    match = re.search(rf"(?ms)^{name}\[.*?^\];", source)
    assert match is not None, f"missing WL definition: {name}"
    return match.group()


def test_addon_writes_code_as_boxes():
    write = _addon_definition("cmdWriteCell")
    assert 'MemberQ[{"Input", "Code", "InlineFormula"}, style]' in write
    assert "Cell[BoxData[content], style" in write
    assert "Cell[content, style" in write

    kernel = _addon_definition("executeCodeNotebookKernel")
    assert 'Cell[BoxData[code], "Input"' in kernel
    assert "ToBoxes[result, StandardForm]" in kernel
    assert 'Cell[BoxData[outputBoxes], "Output"' in kernel
    assert 'Cell[outputInput, "Output"' in kernel  # Fallback if ToBoxes fails.

    frontend = _addon_definition("executeCodeNotebookFrontend")
    assert 'Cell[BoxData[execCode], "Input"' in frontend


def test_addon_returns_json_safe_cell_content_without_double_escaping():
    sanitizer = _addon_definition("jsonSanitize")
    assert "AssociationMap[" not in sanitizer
    assert "AssociationQ[v], Map[jsonSanitize, v]" in sanitizer
    assert "StringQ[v], v" in sanitizer

    read = _addon_definition("cmdGetCellContent")
    assert "jsonSanitize" not in read
    assert '"content" -> If[StringQ[inner], inner, ToString[inner, InputForm]]' in read
    assert '"evaluatable" -> TrueQ[' in read
    assert '<|"error" -> "Invalid cell ID"|>' in read

    preview = _addon_definition("cellToAssoc")
    assert "If[StringQ[extracted], extracted, ToString[extracted, InputForm]]" in preview
    # Python parses the complete BoxData first and caps content_preview to 200 afterwards.
    assert "StringTake[str, UpTo[20000]]" in preview


def test_addon_saves_with_notebook_binding_and_checks_existing_file():
    save = _addon_definition("cmdSaveNotebook")
    assert "hasPath = StringQ[pathRaw] && StringLength[StringTrim[pathRaw]] > 0" in save
    assert "path =!= None" not in save
    assert "Export[Null" not in save
    assert "NotebookSave[nb, expandedPath]" in save
    assert "FileExistsQ[expandedPath] && StringQ[savedFile]" in save
    assert "Export[expandedPath, nb, format]" in save
    assert "requires an explicit path" in save
    assert save.index("If[!StringQ[existingFile],") < save.index("NotebookSave[nb]")
    assert "FileExistsQ[existingFile]" in save


def _record_addon(monkeypatch, result: dict) -> list[tuple[str, dict]]:
    calls = []

    async def fake(command, params):
        calls.append((command, params))
        return result

    monkeypatch.setattr(srv, "_addon_result", fake)
    return calls


async def test_get_cell_content_converts_boxes_to_multiline_code(monkeypatch):
    _record_addon(monkeypatch, {"content": _BOX_DATA, "style": "Input", "evaluatable": True})

    result = json.loads(await srv.get_cell_content("c1"))

    assert result == {"content": "x=1;\nx+2", "style": "Input", "evaluatable": True}


@pytest.mark.parametrize(
    "response",
    [
        {"content": 'Text with a newline:\n"quoted" and \\', "style": "Text"},
        {"content": _BOX_DATA, "error": "Invalid cell ID", "success": False},
    ],
)
async def test_get_cell_content_preserves_plain_text_and_errors(monkeypatch, response):
    _record_addon(monkeypatch, response.copy())

    assert json.loads(await srv.get_cell_content("c1")) == response


async def test_get_cells_converts_boxed_previews_and_preserves_other_cells(monkeypatch):
    _record_addon(
        monkeypatch,
        {
            "total": 4,
            "cells": [
                {"content_preview": _BOX_DATA, "style": "Code"},
                {"content_preview": "A plain preview", "style": "Text"},
                {"content_preview": None, "style": "Input"},
                {"content_preview": 'BoxData[""]', "style": "Input"},
            ],
        },
    )

    result = json.loads(await srv.get_cells())

    assert result["total"] == 4
    assert result["cells"] == [
        {"content_preview": "x=1; x+2", "style": "Code"},
        {"content_preview": "A plain preview", "style": "Text"},
        {"content_preview": None, "style": "Input"},
        {"content_preview": "", "style": "Input"},
    ]


async def test_unparseable_box_data_is_preserved(monkeypatch):
    def fail_to_parse(self, content):
        raise ValueError("cannot decode box data")

    monkeypatch.setattr(BoxDataParser, "parse", fail_to_parse)
    _record_addon(monkeypatch, {"content": _BOX_DATA, "cells": [{"content_preview": _BOX_DATA}]})

    assert json.loads(await srv.get_cell_content("c1"))["content"] == _BOX_DATA
    assert json.loads(await srv.get_cells())["cells"][0]["content_preview"] == _BOX_DATA


@pytest.mark.parametrize(
    ("path", "format"),
    [(None, None), ("D:/notes/live.nb", "Notebook"), ("D:/notes/live.pdf", "PDF")],
)
async def test_notebooks_save_forwards_original_parameters(monkeypatch, path, format):
    expected_format = format or "Notebook"
    response = {"saved": True, "path": path or "D:/notes/live.nb", "format": expected_format}
    calls = _record_addon(monkeypatch, response)

    result = json.loads(await srv.notebooks(action="save", notebook="nb", path=path, format=format, session_id="s1"))

    assert result == response
    assert calls == [
        ("save_notebook", {"notebook": "nb", "path": path, "format": expected_format, "session_id": "s1"})
    ]
