# Mathematica MCP

**A front-end / notebook automation layer for Mathematica, built for AI agents.**

Your AI agent can write Mathematica code. This server lets it *run* that code in your live Mathematica session: create and edit notebooks, build interactive `Manipulate` panels, capture screenshots, verify derivations step by step, and read `.nb` files even without a kernel. Works with Claude, Cursor, VS Code, Codex, and Gemini.

It runs **beside** the official [Wolfram Local MCP](https://www.wolfram.com/artificial-intelligence/mcp/local), not instead of it: Wolfram's server is the reference evaluator and documentation surface; this one owns the live notebook. See [How it compares](#how-it-compares).

[![License: MIT](https://img.shields.io/badge/License-MIT-yellow.svg)](https://opensource.org/licenses/MIT)
[![Python 3.10+](https://img.shields.io/badge/python-3.10+-blue.svg)](https://www.python.org/downloads/)
[![Mathematica 14+](https://img.shields.io/badge/Mathematica-14+-red.svg)](https://www.wolfram.com/mathematica/)
[![CI](https://github.com/AbhiRawat4841/mathematica-mcp/actions/workflows/ci.yml/badge.svg)](https://github.com/AbhiRawat4841/mathematica-mcp/actions/workflows/ci.yml)
[![Repo](https://img.shields.io/github/v/tag/AbhiRawat4841/mathematica-mcp?sort=semver&label=repo)](https://github.com/AbhiRawat4841/mathematica-mcp/releases)
[![Published](https://img.shields.io/pypi/v/mathematica-mcp-full?label=published&cacheSeconds=1800)](https://pypi.org/project/mathematica-mcp-full/)

> Upgrading from an earlier version? See the [Migration Guide](docs/MIGRATION.md).

### Watch it in action

[![Mathematica MCP Demo](https://img.youtube.com/vi/TjGSkvVyc1Y/0.jpg)](https://www.youtube.com/watch?v=TjGSkvVyc1Y)

*An AI agent solving math, generating plots, and controlling a live Mathematica notebook. Errors are returned directly to the agent, no copy-pasting notebook output back into chat.*

---

## Why this exists

LLMs can write Wolfram Language, but they cannot run it, see the result, or fix their own mistakes. This server closes that loop:

- **Live notebook control**: the agent creates, edits, evaluates, and screenshots real notebooks in your running Mathematica front end. Interactive content (`Manipulate`, `Dynamic`, sliders) renders as live panels.
- **Native syntax-highlighted input cells**: `Input` and `Code` cells written via `edit_cells`, `write_cell`, and `evaluate(target="notebook")` are written as `BoxData` so the front end typesets and syntax-colors them like hand-typed code (comments and line breaks preserved).
- **Bound notebook saving**: `notebooks(action="save", path=...)` uses `NotebookSave` for `.nb` so the live window is bound to that file on disk; omitting `path` saves in place only for notebooks that already have a file on disk (new unsaved notebooks return a clear error asking for `path` instead of silently failing or opening a modal dialog).
- **Fast by default**: computation runs on a persistent kernel session that starts warming the moment the server launches; calls return in milliseconds, not the ~13 seconds of a cold `wolframscript` start per request.
- **Self-debugging agents**: Mathematica errors flow back with a `suggested_fix` and, when derivable, a ready-to-run `retry_with` call. No copying red text from the notebook into chat.
- **Derivation checking**: `verify_derivation` validates a chain of mathematical steps and pinpoints the first invalid one.
- **Reads notebooks without a license**: `read_notebook_file` parses `.nb` files in pure Python when no kernel is available (a kernel is used for higher fidelity when present).
- **Local and private**: core execution stays on your machine. Cloud services are contacted only by opt-in tools like `wolfram_alpha`.

---

## What you can ask for

**"Integrate x^2 sin(x) from 0 to pi, then verify the result."**

```text
evaluate("Integrate[x^2 Sin[x], {x, 0, Pi}]")   =>  -4 + Pi^2
verify_derivation(steps=["Integrate[x^2 Sin[x], {x, 0, Pi}]", "-4 + Pi^2"])
=> Step 1 → 2: ✓ VALID
   All steps are valid!
```

**"Plot the sombrero function in a new notebook."**

```text
notebooks(action="create", title="Sombrero")
evaluate("Plot3D[Sinc[Sqrt[x^2+y^2]], {x,-4,4}, {y,-4,4}]", target="notebook")
=> [3D surface plot rendered in the live notebook]
```

**"Give me a Chebyshev polynomial explorer with a degree slider."**

```text
evaluate("Manipulate[Plot[ChebyshevT[n, x], {x, -1, 1}], {n, 0, 30, 1}]", target="notebook")
=> [live slider panel in the notebook; interactive code is auto-routed to the front end]
```

---

## Quick start

**Prerequisites:** [Mathematica 14.0+](https://www.wolfram.com/mathematica/) (15+ recommended) with `wolframscript` on your PATH, and the [uv](https://docs.astral.sh/uv/) package manager.

```bash
# One command, pick your client:
uvx mathematica-mcp-full setup claude-desktop   # or: cursor | vscode | codex | gemini | claude-code
```

Restart Mathematica (so the addon loads) and restart your editor. Then verify:

```bash
uvx mathematica-mcp-full doctor
```

Done - ask your agent for a plot.

> The PyPI package and CLI are named **`mathematica-mcp-full`**.

Manual installation, per-client configuration details, and troubleshooting live in the **[Installation Guide](docs/installation.md)**.

### Windows, Wolfram 15 and current MCP clients

This checkout supports the MCP Python SDK 2.x (`MCPServer`) and retains an SDK 1.x (`FastMCP`) import path. It has been tested with SDK 2.4.1, Pydantic 2.14.4, wolframclient 1.4.0 and Mathematica 15.0.1 on Windows. Use the checkout rather than an older published wheel to get these fixes.

Run `uv sync --locked --python 3.12`, then use the absolute path to `.venv/Scripts/python.exe` with `args: ["-m", "mathematica_mcp"]`. No editor setup command is required. The default `lean` profile exposes 12 tools. For clients that probe before connecting, set `MATHEMATICA_PREWARM=0` to defer the local kernel until the first calculation. See the [generic stdio configuration](docs/installation.md#generic-stdio-client-windows-and-wolfram-15).

For live notebooks only, run `wolframscript -file addon/install.wl` from the checkout and restart your Wolfram notebook kernel. A private headless kernel no longer claims the front end’s addon port.

---

## The lean default

Agents see a consolidated **12-tool** surface (~2.9k tokens of schema) instead of the classic 82 tools (~15k tokens) - a 5x cut in the context an agent pays before doing any work, with the same engine underneath. Prefer everything? `MATHEMATICA_PROFILE=classic` restores the full pre-1.0 surface, and `MATHEMATICA_TOOLSETS` adds opt-in extras to lean.

- Tool reference: **[Technical Reference - Lean Profile Tools](docs/technical-reference.md#complete-tool-reference)**
- Profiles and toolsets: **[Technical Reference - Tool Profiles](docs/technical-reference.md#tool-profiles)**
- How it stays fast: **[Technical Reference - Architecture](docs/technical-reference.md#architecture)**

### Check the addon connection without a notebook query

Call `status` with `{"probe": true}` to send one `ping` to the addon. It uses a separate, short-lived connection and a three-second budget that includes waiting for the client's connection lock. It does not start a fallback kernel or ask for notebook details. A `pong` confirms the addon answered, not that notebook operations or screenshot rendering work. Plain `status` still returns the usual system and profile details.

On failure, `stage` distinguishes waiting for the lock (`waiting_for_lock`), opening the socket (`connecting`), waiting for the first reply bytes (`waiting_for_first_byte`), and receiving bytes without a full newline-delimited response (`waiting_for_lf`). TCP connection alone does not prove the addon handled a request. For additional transport timing, set `MATHEMATICA_WIRE_DIAGNOSTICS=1` in the Python server environment; the additional log lines contain only named stages, timings, byte counts, and fixed error categories, not request or response bodies.

Cancelling an MCP call before the client commits to sending it prevents a queued addon command from being sent later. Cancellation is not a Wolfram interrupt: a command already committed for sending may still run, and the MCP server does not replay it. A probe can still report `waiting_for_lock` while one of those commands is finishing.

### Write cells with JSON content

Pass structured `content` directly to `edit_cells` with `action: "write"` (or to `write_cell` in the classic/full profile, without `action`). A string keeps its existing behavior and defaults to style `Input`. A nonempty array, or an object `{"segments": [...]}`, defaults to `Text` and mixes literal strings with inline cells:

```json
{
  "action": "write",
  "content": [
    "Integral: ",
    {"formula": "Integrate[x^2, x]"},
    {"text": " and code: "},
    {"code": "f[x_] := x^2"}
  ]
}
```

Text segments may also be `{"text": "..."}`; an empty string is valid, but an empty segments array is not. `formula` is typeset without evaluation unless `"evaluate": true` is set. `code` keeps its literal source. A single formula or code object defaults to `InlineFormula`. The equivalent tagged objects use `"type": "text"` with `text`, `"type": "formula"` with `code` or `content`, and `"type": "code"` with `code`.

Use `{"raw": "Cell[...]"}` or `{"type": "raw", "expr": "Cell[...]"}` for a trusted literal Wolfram `Cell`, either nested as a segment or as the entire cell. A top-level raw cell keeps its options, existing `CellID`, and style unless you explicitly pass a different `style`:

```json
{
  "action": "write",
  "content": {
    "raw": "Cell[TextData[{\"A note with \", Cell[BoxData[\"x^2\"], \"InlineFormula\"]}], \"Text\"]"
  }
}
```

### Fold input cells

In the lean profile, call `cells(action="list", style="Input")` and copy the exact live `id` of the input cell. Use `edit_cells(action="fold", cell_id=...)` to hide the input and `edit_cells(action="unfold", cell_id=...)` to show it again. To scope the operation, pass the same notebook ID or an already bound `session_id`. The reply confirms the resulting `cell_open` state.

Folding changes only that input cell’s `CellOpen` option. It keeps the code, the cell group, and existing output cells intact. It does not run the code again, delete it, or redact it from the notebook.

For a new notebook evaluation, opt in with `fold_input: true`:

```json
{"target": "notebook", "code": "Table[n^2, {n, 1, 5}]", "fold_input": true}
```

Synchronous notebook evaluation folds the new input only after a successful result is written. Check `input_folded` in the response; a successful evaluation alone does not confirm folding. Omitting `fold_input` keeps existing behavior. Interactive front-end evaluations (for example, `Manipulate`) do not auto-fold; once the output appears, use `edit_cells(action="fold", cell_id=...)` with the returned input ID.

Both operations require the updated Python MCP server and the matching Wolfram addon. Restarting only the addon listener does not reload its definitions; see [how to reload the addon](addon/README.md#notebook-cells-stuck-at-running).

### Capture screenshots

The lean `screenshot` tool returns a standard MCP `image/png` block first, followed by a short summary. SDK versions that support `structuredContent` also return the MIME type, width, height and PNG byte count there. A summary confirms capture, not that the client gave the image to its model.

For `scope="cell"`, pass the full `id` returned by `cells(action="list", notebook=...)` as `cell_id`, and use the same notebook. Use `scope="expression"` with a small graphic to test image handling without capturing an open notebook. If a capture fails, check the returned tool error before retrying.

If the model sees the summary but not the image, verify that an independent MCP client receives the PNG block. Then compare a small screenshot with a marker visible only in the pixels against a direct image attachment in the same model mode. If direct attachments work but tool images do not, use a client that hands MCP images to its model, or attach a locally saved PNG yourself if it is safe to share. There is no need to make a screenshot publicly accessible.

If your client offers a tool-response inspector, check for a `type: "image"` entry in `result.content`. Treat that as evidence about the response shown by the inspector, not proof that the model received the pixels.

### Google Connected Apps text-content compatibility

Google Connected Apps currently expects structured data to be serialized into `TextContent`. For a Streamable HTTP client that needs this format, send `X-Mathematica-MCP-Result-Format: text-content` on tool discovery and tool calls. A dedicated authenticated reverse proxy can set this header on upstream requests. The header selects a response format, not an authorization policy.

With SDK 2.4.1, core lean tools that already return the same value in `TextContent` omit the redundant `structuredContent` and matching `outputSchema` for opted-in requests. The lean screenshot keeps the original PNG and summary, then appends one JSON text block with `mimeType`, `width`, `height`, and `byteCount` instead of `structuredContent`. SDK 1 also supports the screenshot format, but its existing result and schema behavior for other tools is unchanged.

Without the header, HTTP keeps the standard output; stdio is unaffected. This format does not convert the PNG into text, publish it, or guarantee that Gemini sends it to its model.

### Gemini embedded screenshot compatibility

For Gemini, set `X-Mathematica-MCP-Screenshot-Format: embedded-resource` on authenticated upstream `tools/call` requests through its dedicated Streamable HTTP bridge. This opt-in changes only successful lean `screenshot` responses. The original PNG is carried once as `EmbeddedResource` with `BlobResourceContents`, `mimeType: "image/png"`, and an opaque `urn:` identifier. The identifier is not a URL to fetch; no resource-reading tool, public PNG route, or second image copy is added.

The short screenshot summary and its dimensions/byte-count metadata still accompany the PNG. You can combine this opt-in with `X-Mathematica-MCP-Result-Format: text-content` to keep Gemini’s existing JSON metadata text. The latter header on its own still returns standard `ImageContent`. Neither header authorizes a request. Unmarked HTTP, stdio/DSH, classic screenshots, and other tools retain their existing behavior.

For the local Windows Gemini OAuth bridge, the [source patch helper](scripts/windows/patch_gemini_bridge_screenshot.py) checks the existing forwarding logic, strips client-supplied copies of the new header, and sets it only on the authorized upstream request. Use `check <bridge-server.py>` first, back up that source file, then run `apply <bridge-server.py> --expect-sha256 <reported-digest>`. This does not restart anything or read OAuth state. Reload the updated HTTP backend before enabling the bridge patch, then reload just the bridge. To disable the opt-in, use `rollback` with a fresh digest from `check` and reload the bridge; leave the existing text-content header in place.

The [Gemini transport probe](experiments/gemini-image-probe/README.md#在-gemini-中测试) verified this carrier using independent synthetic challenges. To verify a deployment, open the existing Mathematica app in a fresh Gemini conversation and ask it to read a marker that appears only in the pixels of a synthetic screenshot. Seeing a text summary or a successful HTTP response is not proof of model-side image access.

In a separate in-process stateful SSE check (SDK 2.4.1, MCP 2025-11-25), the rasterizer was stubbed with a synthetic 1280 × 720 PNG of 136,161 bytes. One session alternated unmarked, text-content only, both markers, and unmarked again. Each response carried the same PNG exactly once; the embedded-resource response body was 70 bytes larger than the text-content-only response. This is a server transport measurement, not a Gemini size limit.

Windows rollout (2027-01-01): the existing Gemini bridge and HTTP backend were reloaded; the production tunnel, OAuth configuration, and Wolfram kernel were left in place. Public unauthenticated MCP still returns `401` with the original resource and issuer. Both HTTP formats list the same 12 tools, and a separate DSH capture still returns one standard PNG. In a blind check through the existing production Mathematica app, the user operated native Gemini and relayed the exact seven-digit marker; it matched an independently computed value that was not included in the prompt. The check used a synthetic expression, not a real notebook screenshot.

---

## Streamable HTTP (HTTP transport)

stdio remains the default when you run `python -m mathematica_mcp` with no arguments (existing client setups do not change). To run as a local HTTP service that one or more clients connect to by URL, use **MCP Streamable HTTP** (the modern MCP HTTP transport).

### Start the HTTP server

```powershell
# With this checkout's virtualenv (recommended for local patched builds):
.\.venv\Scripts\python.exe -m mathematica_mcp serve-http --host 127.0.0.1 --port 8765

# Or through the console script installed into that environment:
# .\.venv\Scripts\mathematica-mcp-full.exe serve-http --port 8765

# Or with environment variables only (no subcommand):
# $env:MATHEMATICA_TRANSPORT = "http"; .\.venv\Scripts\python.exe -m mathematica_mcp

# Show all flags:
.\.venv\Scripts\python.exe -m mathematica_mcp serve-http --help
```

Default endpoint: `http://127.0.0.1:8765/mcp`. Liveness endpoint: `GET http://127.0.0.1:8765/healthz` (returns `{"status":"ok",...}`, never requires a token).

Stop with `Ctrl+C` (or a normal SIGINT/SIGTERM/console Ctrl+Break from a process manager). Shutdown runs the same server lifespan cleanup as stdio (`wolfram_process` children stopped, addon socket disconnected, persistent kernel closed) and exits with code `0`. Your open Mathematica front end windows are never closed.

### Authentication and security

- **Loopback by default**: binds `127.0.0.1` and enables the SDK's DNS-rebinding protection (`Host` / `Origin` allowlists for loopback).
- **Non-loopback requires a token**: binding to `0.0.0.0` or a non-loopback IP/hostname is refused at startup unless a bearer token is set.
- **Bearer token**: set `MATHEMATICA_HTTP_TOKEN` (preferred, so the secret is not in process command-line arguments) or `--token`. Clients must send `Authorization: Bearer <token>`; missing or wrong tokens receive HTTP `401` with `WWW-Authenticate: Bearer`.
- **Local proxies**: if the client environment sets `HTTP_PROXY`/`HTTPS_PROXY`, include `127.0.0.1,localhost` in `NO_PROXY` so local HTTP traffic does not go through an external proxy.

### HTTP settings (env and matching `serve-http` flags)

| Setting | Env variable | Default | Meaning |
|---|---|---|---|
| Host | `MATHEMATICA_HTTP_HOST` (`--host`) | `127.0.0.1` | Bind address; non-loopback requires token |
| Port | `MATHEMATICA_HTTP_PORT` (`--port`) | `8765` | TCP port (`0` binds an ephemeral port, useful for tests) |
| Path | `MATHEMATICA_HTTP_PATH` (`--path`) | `/mcp` | MCP endpoint path (`/healthz` is reserved) |
| Token | `MATHEMATICA_HTTP_TOKEN` (`--token`) | unset | Static Bearer token; empty/unset = no auth on loopback |
| Stateless | `MATHEMATICA_HTTP_STATELESS` (`--stateless` / `--no-stateless`) | `false` | Disable `Mcp-Session-Id` session tracking |
| JSON responses | `MATHEMATICA_HTTP_JSON_RESPONSE` (`--json-response`) | `false` | Return JSON responses instead of SSE streams |
| Session idle timeout | `MATHEMATICA_HTTP_SESSION_IDLE_TIMEOUT` (`--session-idle-timeout`) | `1800` s | Stateful session idle timeout; `0`/`none` disables (`http_supervisor.py` defaults to `86400` s unless overridden) |
| Tool profile | `MATHEMATICA_PROFILE` (`--profile`) | `lean` | `lean`, `classic`, `math`, `notebook`, or `full` |
| Kernel prewarm | `MATHEMATICA_PREWARM` (`--no-prewarm`) | on | Boot persistent kernel in background at startup |
| Transport selector | `MATHEMATICA_TRANSPORT` | `stdio` | Set to `http` or `streamable-http` to serve HTTP with plain `python -m mathematica_mcp` |

`--token`, `--host`, `--port`, `--path` etc. override the corresponding environment variables. Non-loopback binding or invalid values fail fast with a clear error before starting the server.

### Connecting clients over HTTP

Start the server first and keep it running (start or open Mathematica 15 separately when you want live notebook tools; kernel math works without a GUI).

**DeepSeek Harness (`cordis.patch.yml` bundle patch)**

```yaml
- insert:
    - id: mcp-mathematica-http
      name: '@deepseek-ai/dsh-mcp-client'
      config:
        serverName: mathematica_http
        transport: streamable-http
        url: http://127.0.0.1:8765/mcp
        # If MATHEMATICA_HTTP_TOKEN is set on the server, also add headers:
        # headers:
        #   Authorization: !!js '`Bearer ${process.env.MATHEMATICA_HTTP_TOKEN}`'
        startupTimeoutMs: 60000
        toolCallTimeoutMs: 360000
        failOnStartupError: true
```

**Claude Code / Cursor / Gemini CLI / Antigravity (`mcpServers` JSON)**

```json
{
  "mcpServers": {
    "mathematica": {
      "url": "http://127.0.0.1:8765/mcp",
      "headers": {
        "Authorization": "Bearer YOUR_TOKEN_HERE"
      }
    }
  }
}
```

(Omit `headers` if the server has no token. VS Code `mcp.json` uses `"servers"` with `"type": "http"` and `"url"` instead.)

**OpenAI Codex (`~/.codex/config.toml`)**

```toml
[mcp_servers.mathematica]
url = "http://127.0.0.1:8765/mcp"
bearer_token_env_var = "MATHEMATICA_HTTP_TOKEN"
startup_timeout_sec = 60.0
tool_timeout_sec = 360.0
```

(Set `bearer_token_env_var` only if a token is required; or use `http_headers = { Authorization = "Bearer ..." }`.)

### Multi-client semantics over HTTP

- One HTTP server process owns **one shared backend**: all HTTP sessions in that process share the same persistent kernel/addon connection and global kernel variables. The `session_id` tool argument selects notebook windows, not isolated variable namespaces.
- Closing one client session (HTTP `DELETE`, disconnect, or idle timeout) **only ends that HTTP session** — it does not shut down the kernel or other connected clients. Server-level cleanup runs once when the HTTP server itself stops.
- Parallel requests from multiple clients are subject to Wolfram kernel evaluation serialization; for independent isolated kernels prefer separate server processes (or stdio per client).
- In DSH, use `serverName: mathematica` if this HTTP entry replaces your stdio entry, or keep a distinct name such as `mathematica_http` to run both side by side.

### Windows auto-start at user logon

Helper scripts under `scripts/windows/` register a per-user **logon** Scheduled Task named `MathematicaMCP-HTTP` (non-elevated `Interactive` principal, so it runs in your desktop session and can reach a live Mathematica front end). If Scheduled Task registration is not permitted, it falls back to a shortcut in your Startup folder.

- **Windowless launch**: Task Scheduler starts `.venv` `pythonw.exe` (a GUI-subsystem launcher) running `http_supervisor.py`, which starts the HTTP child with `CREATE_NO_WINDOW`. No console windows appear.
- **Supervision and logs**: `http_supervisor.py` restarts a crashed HTTP child with bounded backoff (`3s` up to `60s`), rotates `logs/server.*.log` (keeps current + `.1` + `.2`), and writes state to `service-state.json`. It defaults `MATHEMATICA_PREWARM=0` (so an idle auto-started service holds no Wolfram kernel license until the first kernel call) and `MATHEMATICA_HTTP_SESSION_IDLE_TIMEOUT=86400` (overridable via environment, while `serve-http` itself still defaults to `1800` s). On Windows, if graceful `CTRL_BREAK_EVENT` fails or times out, `stop_child` (waiting `1s` on signal failure or `10s` otherwise) and `http_service_ctl.py stop` fall back to `taskkill /PID <pid> /T /F` before terminating the process.
- **Runtime directory**: defaults to a `http-service` folder beside the checkout (`<checkout-parent>/http-service`) so logs and state never dirty the repo. To enable Bearer auth for the auto-started service, write the token into `<runtime-dir>/http-token.txt` and restart the service (token is passed via environment, not command-line args).

```powershell
$repo = 'D:\path\to\mathematica-mcp'   # replace with your checkout

# Register logon auto-start and start immediately:
powershell -NoProfile -ExecutionPolicy Bypass -File "$repo\scripts\windows\install-http-autostart.ps1" -StartNow

# Manage service lifecycle (stop is graceful: child runs lifespan cleanup, exit code 0):
& "$repo\.venv\Scripts\python.exe" "$repo\scripts\windows\http_service_ctl.py" status --runtime-dir "$repo\..\http-service"
& "$repo\.venv\Scripts\python.exe" "$repo\scripts\windows\http_service_ctl.py" restart --runtime-dir "$repo\..\http-service"
& "$repo\.venv\Scripts\python.exe" "$repo\scripts\windows\http_service_ctl.py" stop --runtime-dir "$repo\..\http-service"
& "$repo\.venv\Scripts\python.exe" "$repo\scripts\windows\http_service_ctl.py" start --runtime-dir "$repo\..\http-service"

# Remove auto-start registration and stop the service:
# powershell -NoProfile -ExecutionPolicy Bypass -File "$repo\scripts\windows\install-http-autostart.ps1" -Uninstall
```

Note that `stop` uses a graceful flag file (and `start` runs `schtasks /Run` when the Scheduled Task is registered). These scripts only install/manage the HTTP server process; they never modify any agent/client MCP configuration files.

---

## How it compares

Runs **alongside** the official Wolfram Local MCP (`setup <client> --with-official` configures both side by side). The differentiator is live notebook / front-end automation:

| Capability | Official Wolfram Local MCP | **This MCP** |
|------------|:--------------------------:|:------------:|
| Wolfram-Language evaluation | `WolframLanguageEvaluator` | `evaluate` (warm persistent kernel) |
| Wolfram Alpha | `WolframAlpha` | `wolfram_alpha` (opt-in `cloud`) |
| Symbol docs / definitions | `SymbolDefinition`, `CreateSymbolDoc` | `symbols` extra (`get_symbol_info`) |
| Read a notebook file | `ReadNotebook` (needs kernel) | **`read_notebook_file` - works with no kernel / license (Python fallback)** |
| Write a notebook file | `WriteNotebook` | `notebooks`, `edit_cells` (live front-end) |
| Live notebook control (create/edit/eval/screenshot) | No | **Yes** |
| Interactive UIs (sliders, `Manipulate`) | No | **Yes, in the live front-end** |
| Derivation verification | No | **`verify_derivation`** |
| Doc search / code inspection / test reports | `CodeInspector`, `TestReport` | Deliberately **not duplicated** - use the official server |

---

## Who this is for

| Audience | Use case |
|----------|----------|
| Researchers using LLM coding assistants | Run Mathematica from Claude/Cursor/VS Code without leaving your editor |
| Data scientists | Import, transform, and visualize data through natural language |
| Educators | Create interactive Mathematica notebooks through AI conversation |
| **Not for** | Production web services, untrusted multi-tenant environments |

---

## Documentation

*   **[Installation Guide](docs/installation.md)**: manual setup, per-client configs, troubleshooting
*   **[Migration Guide](docs/MIGRATION.md)**: upgrading between versions
*   **[Technical Reference](docs/technical-reference.md)**: architecture, tools, and configuration
*   **[Security Model](SECURITY.md)**: threat model, permissions, and vulnerability reporting
*   **[Benchmarks](docs/benchmarks.md)**: performance data and reproduction steps
*   **[Examples](docs/examples/)**: worked agent conversations (symbolic calculus, notebook analysis)
*   **[Contributing](CONTRIBUTING.md)**: development setup, testing, and PR process
*   **[Changelog](CHANGELOG.md)**: version history

---

## License
MIT License
