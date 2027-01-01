from __future__ import annotations

import re
from pathlib import Path

_REPO_ROOT = Path(__file__).resolve().parents[1]
ADDON_SOURCE = _REPO_ROOT / "addon" / "MathematicaMCP.wl"
CONNECTION_SOURCE = _REPO_ROOT / "src" / "mathematica_mcp" / "connection.py"


def _addon_source() -> str:
    return ADDON_SOURCE.read_text(encoding="utf-8")


def _wl_definition(source: str, name: str) -> str:
    match = re.search(rf"(?ms)^{re.escape(name)}\[.*?^\];", source)
    assert match is not None, f"missing {name} definition"
    return match[0]


def test_addon_get_notebooks_returns_dispatcher_association():
    source = _addon_source()

    assert '"notebooks" -> Map[notebookToAssoc, nbs]' in source
    assert '"count" -> Length[nbs]' in source


def test_addon_status_handles_inactive_frontend():
    source = _addon_source()

    assert 'frontEndInfo = Quiet[Check[SystemInformation["FrontEnd"], $Failed]]' in source
    assert "AssociationQ[frontEndInfo]" in source
    assert "If[!ListQ[nbs], nbs = {}]" in source


def test_addon_notebook_creation_rejects_failed_frontend_document():
    source = _addon_source()

    assert "If[!validNotebookQ[nb]," in source
    assert "Failed to create notebook. Mathematica front end may not be active." in source
    assert "No valid notebook available. Mathematica front end may not be active." in source


def test_addon_auth_token_is_string_before_string_length():
    source = _addon_source()

    assert 'If[!StringQ[$MCPAuthToken], $MCPAuthToken = ""];' in source
    assert "StringQ[$MCPAuthToken] && StringLength[$MCPAuthToken] > 0" in source


def test_addon_listener_frames_and_authenticates_before_frontend_attachment():
    source = _addon_source()
    listener = _wl_definition(source, "StartMCPServer")
    handler = _wl_definition(source, "handleConnection")
    route = _wl_definition(source, "processCommand")

    assert "With[{hadFrontEnd = TrueQ[$Notebooks]}," in listener
    assert "Function[packet, handleConnection[packet, hadFrontEnd]]" in listener
    assert 'HandlerFunctionsKeys -> {"SourceSocket", "DataBytes"}' in listener
    assert handler.startswith("handleConnection[assoc_Association, startedWithFE_] :=")
    assert "UsingFrontEnd[" not in listener + handler
    assert (
        'response = If[!AssociationQ[request], <|"status" -> "error", "message" -> "Invalid JSON request"|>, '
        "processCommand[request, startedWithFE] ];"
    ) in " ".join(handler.split())
    assert route.startswith("processCommand[request_Association, startedWithFE_] :=")
    assert 'id = Lookup[request, "id", CreateUUID[]];' in route
    assert 'command = Lookup[request, "command", "unknown"];' in route
    assert 'params = Lookup[request, "params", <||>];' in route
    assert 'token = Lookup[request, "token", ""];' in route
    auth = (
        "If[StringQ[$MCPAuthToken] && StringLength[$MCPAuthToken] > 0 && token =!= $MCPAuthToken, "
        'Return[<|"id" -> id, "status" -> "error", "message" -> "Unauthorized"|>] ];'
    )
    dispatch = (
        'If[command =!= "ping" && TrueQ[startedWithFE] && !TrueQ[$Notebooks], '
        'wireStage["attach_intent"]; UsingFrontEnd[ wireStage["attach_entered"]; '
        "processAuthenticatedCommand[id, command, params] ], processAuthenticatedCommand[id, command, params] ]"
    )
    flat_route = " ".join(route.split())
    assert f'{auth} wireStage["authenticated"]; {dispatch} ];' in flat_route
    assert route.count("processAuthenticatedCommand[") == 2  # mutually exclusive; no replay on attach failure
    assert "dispatchCommand[" not in route


def test_addon_authenticated_dispatch_preserves_wire_contract():
    source = _addon_source()
    handler = _wl_definition(source, "handleConnection")
    dispatch = _wl_definition(source, "processAuthenticatedCommand")
    assert r'messages = Select[StringSplit[combined, "\n"], StringLength[#] > 0 &]' in handler
    assert r'If[!StringEndsQ[combined, "\n"],' in handler
    assert "messages = Most[messages]" in handler
    assert 'request = Quiet[ImportString[msg, "RawJSON"]];' in handler
    assert r'responseStr <> "\n"' in handler
    assert dispatch.count("result = dispatchCommand[command, params]") == 1
    assert '<|"id" -> id, "status" -> "error", "message" -> result["error"]|>' in dispatch
    assert '<|"id" -> id, "status" -> "success", "result" -> result|>' in dispatch
    assert 'If[MemberQ[{"get_notebooks", "batch_commands"}, command],' in dispatch
    assert "SelectedNotebook[], $MCPActiveNotebook" in dispatch
    assert dispatch.index("dispatchCommand[") < dispatch.index("truncateLargeResult[")
    assert dispatch.index("truncateLargeResult[") < dispatch.index("mcpStateDelta[")
    assert dispatch.endswith("maybeCompressResponse[response, params]\n];")

    assert '"ping", cmdPing[params],' in _wl_definition(source, "dispatchCommand")
    ping = re.search(r"(?ms)^cmdPing\[_\] := <\|(.*?)^\|>;", source)
    assert ping is not None
    assert '"pong" -> True' in ping[1] and '"protocol_version" -> $MCPProtocolVersion' in ping[1]
    assert "FrontEnd" not in ping[1] and "Notebook" not in ping[1]


def test_addon_stage_trace_is_off_bounded_and_literal_only():
    source = _addon_source()
    trace = _wl_definition(source, "wireStage")
    handler = _wl_definition(source, "handleConnection")
    route = _wl_definition(source, "processCommand")
    dispatch = _wl_definition(source, "processAuthenticatedCommand")
    assert 'Begin["`Private`"];' in source[: source.index("$MCPWireTraceEnabled")]
    assert "If[!ValueQ[$MCPWireTraceEnabled], $MCPWireTraceEnabled = False];" in source
    assert "If[!ValueQ[$MCPWireStages], $MCPWireStages = {}];" in source
    signature, body = trace.split(":=", 1)
    allowed = set(re.findall(r'"([a-z_]+)"', signature))
    assert allowed == {
        "callback_entry",
        "frame_complete",
        "authenticated",
        "attach_intent",
        "attach_entered",
        "dispatch",
        "write_start",
        "write_returned",
    }
    assert " ".join(body.split()) == (
        "If[TrueQ[$MCPWireTraceEnabled], With[{stages = Append[$MCPWireStages, stage]}, "
        "$MCPWireStages = Take[stages, -Min[24, Length[stages]]] ] ];"
    )
    calls = re.findall(r"wireStage\[(.*?)\]", source.replace(trace, ""), re.DOTALL)
    assert set(calls) == {f'"{stage}"' for stage in allowed}
    assert handler.index('wireStage["callback_entry"]') < handler.index('assoc["SourceSocket"]')
    assert handler.index("messages = Most[messages]") < handler.index('wireStage["frame_complete"]')
    assert handler.index('wireStage["frame_complete"]') < handler.index("ImportString[")
    assert re.findall(
        r'wireStage\["write_start"\];\s*(BinaryWrite\[.*\];)\s*wireStage\["write_returned"\];', handler
    ) == [
        "BinaryWrite[socket, StringToByteArray[StringJoin[responseStrs]]];",
        'BinaryWrite[socket, StringToByteArray[StringJoin[responseStrs], "UTF-8"]];',
    ]
    assert route.index('wireStage["attach_intent"]') < route.index("UsingFrontEnd[")
    assert route.index("UsingFrontEnd[") < route.index('wireStage["attach_entered"]')
    assert dispatch.index('wireStage["dispatch"]') < dispatch.index("dispatchCommand[")


def test_addon_multiline_code_parses_as_single_held_expression():
    source = _addon_source()

    assert "parseHeldCode[code_String]" in source
    assert 'ToExpression["(" <> code <> ")", InputForm, HoldComplete]' in source
    assert "ToExpression[code, InputForm, HoldComplete]" not in source


def test_addon_frontend_eval_tools_share_honest_pending_contract():
    """All three front-end-dispatch tools (executeCodeNotebookFrontend,
    cmdEvaluateCell, cmdExecuteSelection) cap the in-handler poll at 0.2s and
    return the honest evaluation_pending shape when no output cell is observed.
    The old CurrentValue[Evaluating]/0.5s early-return heuristic is gone."""
    source = _addon_source()

    assert 'FrontEndTokenExecute[nb, "EvaluateCells"]' in source
    # 0.2s grace cap in all three front-end-eval commands.
    assert source.count("pollCap = Min[maxWait, 0.2]") == 3
    # Honest pending status in all three.
    assert source.count('"status" -> "evaluation_pending"') == 3
    # evaluate_cell + execute_selection expose the evaluated:false pending flag.
    assert source.count('"evaluated" -> False') == 2
    # The dead-time 10s poll and the Evaluating-based heuristic are gone.
    assert "Min[maxWait, 10" not in source
    assert "observedEvaluation" not in source


def test_addon_state_delta_gated_to_notebook_commands():
    source = _addon_source()

    match = re.search(r"\$MCPStateDeltaCommands\s*=\s*\{(.*?)\};", source, re.DOTALL)
    assert match, "$MCPStateDeltaCommands list missing from addon source"
    commands = re.findall(r'"([^"]+)"', match.group(1))
    assert "write_cell" in commands
    assert "batch_commands" in commands
    assert "execute_code" not in commands
    assert "ping" not in commands
    # The delta is attached only for allowlisted commands, not unconditionally.
    assert "MemberQ[$MCPStateDeltaCommands, command]" in source


def test_addon_state_delta_kernel_busy_is_honest():
    source = _addon_source()

    # The selected-notebook branch reads the real front-end evaluation state.
    assert '"kernel_busy" -> TrueQ[Quiet[CurrentValue[nb, Evaluating]]]' in source
    # Hardcoded False survives only in the no-notebook and error-fallback branches.
    assert source.count('"kernel_busy" -> False') == 2


def test_addon_kernel_writer_renders_interactive_heads_as_boxes():
    """kernel-mode writer must render Manipulate/DynamicModule/Dynamic/Animate as
    boxes (live panel), not InputForm text. is_graphics stays graphics-only."""
    source = _addon_source()

    assert "renderAsBoxes = isGraphics || MatchQ[result, _Manipulate | _DynamicModule | _Dynamic | _Animate]" in source
    # The output-cell boxes branch keys off renderAsBoxes, not isGraphics.
    assert "renderAsBoxes,\n      Cell[BoxData[ToBoxes[result]]" in source
    # is_graphics response field is unchanged (graphics predicate only).
    assert '"is_graphics" -> isGraphics' in source


def test_protocol_version_in_lockstep():
    assert "$MCPProtocolVersion = 4" in _addon_source()
    assert "ADDON_PROTOCOL_VERSION = 4" in CONNECTION_SOURCE.read_text(encoding="utf-8")
