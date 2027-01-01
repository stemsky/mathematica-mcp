# MathematicaMCP Addon

The Wolfram Language package that enables external control of Mathematica via socket connection.

## What It Does

This addon creates a TCP socket server (default port 9881) inside the Mathematica frontend. External programs can connect and send JSON commands to:

- Query and manipulate open notebooks
- Execute Wolfram Language code
- Take screenshots of notebooks and cells
- Navigate within notebooks
- Export to various formats

## Installation

### Auto-Load on Startup (Recommended)

From the **mathematica-mcp** root directory:
```bash
wolframscript -file addon/install.wl
```

This writes a loader to `~/Library/Wolfram/Kernel/init.m` (macOS) or `%APPDATA%\Wolfram\Kernel\init.m` (Windows). The loader points to this checkout; reinstall it after moving the directory. It runs only with `$Notebooks` enabled, so a private computational kernel cannot take the frontend port.

**After installation, restart your notebook kernel** and evaluate a cell. On Windows, launch Wolfram 15 with `WolframNB.exe`. A running desktop alone may not have started a kernel yet. A listener started explicitly inside `UsingFrontEnd` also keeps frontend access during socket callbacks.

### Manual Load

In Mathematica:
```mathematica
Get["/path/to/mathematica-mcp/addon/MathematicaMCP.wl"]
StartMCPServer[]
```

## Usage

### Server Control

```mathematica
(* Start the server *)
StartMCPServer[]
(* Output: [MathematicaMCP] Server started on port 9881 *)

(* Check status *)
MCPServerStatus[]
(* Output: <|"running" -> True, "port" -> 9881, "listener" -> ...|> *)

(* Restart *)
RestartMCPServer[]

(* Stop *)
StopMCPServer[]
```

### Configuration

Change port (before starting):
```mathematica
MathematicaMCP`Private`$MCPPort = 9882;
StartMCPServer[]
```

Enable debug logging:
```mathematica
MathematicaMCP`Private`$MCPDebug = True;
```

## Command Protocol

Success responses of notebook-touching commands (`create_notebook`, `write_cell`, `evaluate_cell`, `get_cells`, `batch_commands`, ...) additionally carry a `state_delta` field: `{"notebook": ..., "cell_count": ..., "kernel_busy": ...}` where `kernel_busy` reflects the command's target notebook's `Evaluating` state (protocol 4; it cannot observe an in-flight front-end evaluation from the socket handler - use the `evaluation_pending`/`evaluation_complete` fields for progress). Pure-kernel commands omit it for speed.

Commands are sent as JSON over TCP:

```json
{
  "command": "execute_code",
  "params": {
    "code": "1 + 1",
    "format": "text"
  }
}
```

Response:
```json
{
  "id": "...",
  "status": "success",
  "result": {
    "success": true,
    "output": "2",
    "output_tex": "2",
    "output_inputform": "2"
  }
}
```

## Available Commands

### Status
- `ping` - Returns `{"pong": true, "timestamp": "...", "version": "...", "protocol_version": 4}`
- `get_status` - Returns frontend/kernel version, open notebook count, `mcp_port`, `mcp_server_running`, and `protocol_version` (the Python client compares it against its expected version to detect a stale addon)

### Notebooks
- `get_notebooks` - List all open notebooks
- `get_notebook_info` - Details about a notebook
- `create_notebook` - Create new notebook
- `save_notebook` - Save notebook
- `close_notebook` - Close notebook

### Cells
- `get_cells` - List cells (optional style filter)
- `get_cell_content` - Get cell content
- `write_cell` - Insert new cell
- `delete_cell` - Remove cell
- `set_cell_open` - Set only the `CellOpen` option on a resolved `Input` cell; used by lean `edit_cells` fold/unfold
- `evaluate_cell` - Evaluate specific cell

### Execution
- `execute_code` - Run code, return result
- `execute_code_notebook` - Run code via notebook evaluation
- `execute_code_notebook_fold_input` - Opt-in notebook evaluation with folding after synchronous output; a separate command lets older addons reject the request before running any input
- `execute_selection` - Evaluate current selection
- `batch_commands` - Execute multiple commands in one request

### Variable Introspection
- `list_variables` - List defined variables
- `get_variable` - Get a variable's value
- `set_variable` - Set a variable's value
- `clear_variables` - Clear variables
- `get_expression_info` - Inspect expression structure

### Error Recovery
- `get_messages` - Retrieve kernel messages

### Screenshots
- `screenshot_notebook` - Rasterize entire notebook
- `screenshot_cell` - Rasterize single cell
- `rasterize_expression` - Render expression to image

### Navigation
- `select_cell` - Select a cell
- `scroll_to_cell` - Scroll to cell

### File Handling
- `open_notebook_file` - Open a notebook file
- `run_script` - Run a Wolfram script

### Debugging
- `trace_evaluation` - Trace expression evaluation
- `time_expression` - Time expression evaluation
- `check_syntax` - Check code syntax

### Data I/O
- `import_data` - Import data from file
- `export_data` - Export data to file
- `list_import_formats` - List supported import formats

### Visualization
- `export_graphics` - Export graphics to file

### Export
- `export_notebook` - Export to PDF/HTML/TeX/Markdown

## Uninstallation

Back up `$UserBaseDirectory/Kernel/init.m`. Remove only the `(* MathematicaMCP - Auto-load for LLM control *)` marker and the following `If[TrueQ[$Notebooks], ...]` line. Older installers wrote separate `Get` and `StartMCPServer[]` lines there instead. Leave unrelated initialization code intact. Restart the kernel or call `StopMCPServer[]` to end the current listener.

## Evaluation Architecture

The addon uses two distinct kernel links for evaluation:

- **Preemptive link** - All `SocketListen` handlers (including `execute_code`, `ping`, and MCP commands) run here. Can interrupt the main link. Fast and independent.
- **Main link** - `evaluate_cell` and `execute_code_notebook` in frontend mode dispatch to this link via `FrontEndTokenExecute["EvaluateCells"]`. Queued and single-threaded. Also used by Shift+Enter in the notebook UI.

`execute_code_notebook` supports two modes:
- **`mode="kernel"`** (default): Evaluates code directly on the preemptive link using `AbsoluteTiming`, writes the output cell manually. No polling. Fastest path (~50ms). Interactive results (`Manipulate`/`Dynamic`/`Animate`) are written as rendered boxes (a live panel); other non-graphics results as `InputForm` text.
- **`mode="frontend"`**: Dispatches via `FrontEndTokenExecute["EvaluateCells"]` to the main link and returns quickly (in-handler wait capped at 0.2s; the front end cannot complete while the handler runs). The normal response is `status: "evaluation_pending"` with `evaluation_complete: false` - the evaluation runs after the call returns and its output cell lands in the notebook (re-check with `get_cells`). Required for `Manipulate`, `Dynamic`, and other FrontEnd-dependent content. `evaluate_cell` and `evaluate_selection` follow the same pending contract (protocol 4).

## Troubleshooting

### Port Already in Use
```mathematica
MathematicaMCP`Private`$MCPPort = 9882;
RestartMCPServer[]
```

Then set `MATHEMATICA_PORT=9882` environment variable for the Python client.

### Server Won't Start
In the existing Mathematica notebook kernel, check whether this addon owns a listener:

```mathematica
MathematicaMCP`MCPServerStatus[]
```

This reports listener state, not whether a request completed. If the server is stopped, use ``MathematicaMCP`StartMCPServer[]``. If the port is occupied by another application, identify the owner before changing the port; do not close unrelated sockets.

### Commands Not Working
From the lean MCP client, call `status` with `{"probe": true}` once. It reports whether the client was still waiting for its lock or whether it sent the ping and got no reply. If it returns `pong`, try the specific notebook operation separately. Do not poll this probe or repeatedly queue ordinary `status` calls while a request is stuck.

If transport timing is needed, use `MATHEMATICA_WIRE_DIAGNOSTICS=1` in the Python MCP process. Leave the Wolfram addon's `$MCPDebug` off in routine use; that older debug mode can print raw messages.

A direct `ping` is authenticated but does not enter `UsingFrontEnd`. To diagnose a sent request with no reply, enable the optional in-memory trace in the existing notebook kernel, run one probe, then read and disable the trace:

```mathematica
MathematicaMCP`Private`$MCPWireStages = {};
MathematicaMCP`Private`$MCPWireTraceEnabled = True;
(* Call status with {"probe": true} from the MCP client. Then evaluate: *)
MathematicaMCP`Private`$MCPWireStages
(* After reading the result: *)
MathematicaMCP`Private`$MCPWireTraceEnabled = False;
MathematicaMCP`Private`$MCPWireStages = {};
```

The trace holds up to 24 fixed stage names, with no request contents. An empty trace means no callback entry was recorded; `write_returned` means `BinaryWrite` returned, not that the client received the frame.

### A listener is present but the callback never starts

A bound port and a registered `DataReceived` handler do not prove that a socket event was delivered to the handler. If a fresh, one-shot `status` probe reports `waiting_for_first_byte` with `received_bytes: 0` and a verified, enabled trace records no `callback_entry`, do not keep sending requests. This is different from a trace that reaches `attach_intent` or `dispatch`: it does not identify a front-end call that is blocking.

In a verified Windows/Wolfram 15 incident, the affected notebook kernel could still evaluate notebook input, but no socket callback entry was recorded for the probes. Restarting the listener, reloading the package, and re-registering the callback in that same kernel did not restore replies. A **new Local notebook kernel** restored replies, normal `status`, and the screenshot path. This does not identify the original trigger.

If you choose that recovery, first save affected notebooks and any in-memory values or results you need. **Evaluation > Quit Kernel > Local** resets variables, definitions, and evaluations shared by that kernel. Start the new kernel by evaluating a notebook cell; if the addon is configured to autoload, it will bind its listener again. Verify one probe returns `pong`, then test the specific operation (for screenshots, use an expression that renders only synthetic pixels). There is no need to restart the HTTP or OAuth bridge for this recovery.

### Notebook Cells Stuck at "Running..."

A previous computation can block the main link while the preemptive link remains usable. For example, a `Manipulate` slider may still respond while a notebook cell shows "Running...".

If you choose to restart the kernel, follow the save and recovery precautions above; rerun `StartMCPServer[]` only if your fresh kernel does not autoload the listener.

**Note:** `RestartMCPServer[]` only restarts the TCP socket listener - it does **not** clear the main link queue. Use it only when the MCP connection itself is broken (timeouts with no response).

Restarting the listener does not reload changed addon code. To load an updated package without restarting the kernel, wait for evaluations to finish, then run `StopMCPServer[]`, `Get["/absolute/path/to/MathematicaMCP.wl"]`, and `StartMCPServer[]` in that same Mathematica notebook kernel. Check that the package loaded before starting the listener. This briefly disconnects MCP clients.
