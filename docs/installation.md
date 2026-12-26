# Installation Guide

There are two ways to install mathematica-mcp:

| Method | Best For | Time |
|--------|----------|------|
| [Quick Start](#quick-start-recommended) | Most users | ~2 minutes |
| [Manual Installation](#manual-installation) | Developers, custom setups | ~10 minutes |

---

## Quick Start (Recommended)

### Prerequisites

Before running the setup command, ensure you have:

1. **Mathematica 14.0+** with `wolframscript` in your PATH
   ```bash
   # Verify wolframscript is available
   wolframscript -version
   ```
   
   If not found, add to your PATH:
   - **macOS**: Add to `~/.zshrc`: `export PATH="/Applications/Mathematica.app/Contents/MacOS:$PATH"`
   - **Linux**: Add to `~/.bashrc`: `export PATH="/usr/local/Wolfram/Mathematica/14.0/Executables:$PATH"`
   - **Windows**: Add `C:\Program Files\Wolfram Research\Mathematica\14.0\` to system PATH

2. **uv package manager**
   ```bash
   # macOS/Linux
   curl -LsSf https://astral.sh/uv/install.sh | sh
   
   # Windows
   powershell -c "irm https://astral.sh/uv/install.ps1 | iex"
   ```

### One-Command Setup

Once prerequisites are installed, run **one** of these commands based on your editor:

```bash
# For Claude Desktop
uvx mathematica-mcp-full setup claude-desktop

# For Cursor
uvx mathematica-mcp-full setup cursor

# For VS Code (requires GitHub Copilot Chat extension)
uvx mathematica-mcp-full setup vscode

# For OpenAI Codex CLI
uvx mathematica-mcp-full setup codex

# For Google Gemini CLI
uvx mathematica-mcp-full setup gemini

# For Claude Code CLI
uvx mathematica-mcp-full setup claude-code

# Optional: select a tool profile (default is "lean"; use "classic" for the full pre-1.0 surface)
uvx mathematica-mcp-full setup claude-desktop --profile classic
```

Then **restart Mathematica** (this loads the addon) and **restart your editor**. Done!

<details>
<summary>VS Code: Alternative setup via Command Palette</summary>

> **Prerequisite:** [GitHub Copilot Chat](https://marketplace.visualstudio.com/items?itemName=GitHub.copilot-chat) extension must be installed - MCP support is built into Copilot.

1. Press `Cmd+Shift+P` (Mac) / `Ctrl+Shift+P` (Windows)
2. Type "MCP" → Select **"MCP: Add Server"**
3. Choose **"Command (stdio)"** - *not "pip"*
4. Enter command: `uvx`
5. Enter args: `mathematica-mcp-full`
6. Name it: `mathematica`
7. Choose scope: Workspace or User

</details>

### Verify Installation

```bash
uvx mathematica-mcp-full doctor
```

---

## Manual Installation

Use this method if you want to:
- Modify or extend the MCP server code
- Use a development version
- Have more control over the installation

### Prerequisites

- **Mathematica 14.0+** - [Download](https://www.wolfram.com/mathematica/)
- **Python 3.10+** - [Download](https://www.python.org/downloads/)
- **wolframscript in your PATH** - See [below](#add-wolframscript-to-path)
- **uv package manager** - [Docs](https://docs.astral.sh/uv/)

#### Install uv

**Mac/Linux:**
```bash
curl -LsSf https://astral.sh/uv/install.sh | sh
```

**Windows:**
```powershell
powershell -c "irm https://astral.sh/uv/install.ps1 | iex"
```

#### Add wolframscript to PATH

After installing Mathematica, ensure `wolframscript` is accessible from your terminal.

**macOS** - add to `~/.zshrc` or `~/.bashrc`:
```bash
export PATH="/Applications/Mathematica.app/Contents/MacOS:$PATH"
```

**Linux** - The installer typically creates symlinks in `/usr/local/bin`. If not:
```bash
export PATH="/usr/local/Wolfram/Mathematica/14.0/Executables:$PATH"
```

**Windows** - Mathematica usually adds it automatically. If not, add to your system PATH:
```
C:\Program Files\Wolfram Research\Mathematica\14.0\
```

**Verify installation:**
```bash
wolframscript -version
```

---

### Step 1: Clone and Install the Package

```bash
# Clone the repository
git clone https://github.com/AbhiRawat4841/mathematica-mcp.git
cd mathematica-mcp

# Install dependencies
uv sync
```

### Step 2: Install Mathematica Addon

The addon is required for live notebook tools, not for standalone kernel computations or offline notebook reading. Back up any customized `$UserBaseDirectory/Kernel/init.m` before installing.

```bash
wolframscript -file addon/install.wl
```

### Step 3: Restart Mathematica

**Close and reopen Mathematica** for the addon to load automatically.

After restarting, check the **Messages** window (⌘+Shift+M on macOS). You should see:
```
[MathematicaMCP] Server started on port 9881
```

If the server didn't start, manually start it in any Mathematica notebook:
```mathematica
Needs["MathematicaMCP`"]
StartMCPServer[]
```

### Step 4: Configure Your Editor

#### Generic stdio client (Windows and Wolfram 15)

Use a checkout containing these fixes, not an older published wheel. In the repository root, run `uv sync --locked --python 3.12` (add `--extra dev` for tests). Point your client at the environment directly. `python -m mathematica_mcp` starts stdio; there is no `serve` or `mcp` subcommand. Replace the example paths and system drive with your own. For clients that use an `mcpServers` map, this is the value of one entry:

```json
{
  "command": "D:\\work\\mathematica-mcp\\.venv\\Scripts\\python.exe",
  "args": [
    "-m",
    "mathematica_mcp"
  ],
  "cwd": "D:\\work\\mathematica-mcp",
  "env": {
    "PYTHONIOENCODING": "utf-8",
    "PYTHONUTF8": "1",
    "SYSTEMDRIVE": "C:",
    "MATHEMATICA_PROFILE": "lean",
    "MATHEMATICA_PREWARM": "0",
    "MATHEMATICA_KERNEL_PATH": "C:\\Program Files\\Wolfram Research\\Wolfram\\15.0\\WolframKernel.exe",
    "MATHEMATICA_WOLFRAMSCRIPT_PATH": "C:\\Program Files\\Wolfram Research\\Wolfram\\15.0\\wolframscript.exe"
  }
}
```

- **Environment:** keep `SystemRoot`, `PATH`, `TEMP`, `TMP`, `USERPROFILE`, `APPDATA` and `LOCALAPPDATA` from the signed-in user. In a minimal Windows environment the tested Wolfram installation also needed `SYSTEMDRIVE`; without it even an activated installation reported a license error. All `env` values are strings. If the client does not accept `cwd`, omit it and use absolute notebook paths.
- **Discovery:** `MATHEMATICA_KERNEL_PATH` selects a kernel executable, not the notebook UI. Automatic detection includes the unified `Wolfram` directory as well as older `Mathematica` installations. `MATHEMATICA_WOLFRAMSCRIPT_PATH` overrides `PATH` for the cold fallback. These are paths to executables, without embedded shell quotes.
- **Probes:** `MATHEMATICA_PREWARM=0` defers kernel startup to the first computation. This avoids consuming another license seat when a client starts a short-lived negotiation process. Without the override, prewarm runs in the background. Allow for kernel startup in the first tool timeout, not just in the connection timeout.
- **Notebook control:** the server does not launch an interactive desktop. Start Wolfram 15 (`WolframNB.exe`) and evaluate a cell in a new notebook to start a local kernel if needed. After installing or moving the checkout, rerun the addon installer and restart that kernel. Check `status()` for `connection_mode: addon` and addon protocol `4`. Without it, kernel computation and offline notebook parsing still work, but live notebook tools do not.
- **Sessions:** each stdio process can own a separate local kernel. The addon on `127.0.0.1:9881` belongs to one front-end kernel. Several clients targeting it share kernel state; use `session_id` to select separate notebooks, not to isolate variables. Closing stdio stops owned workers, not the user’s front end.

The MCP Python SDK 2.x renamed `FastMCP` to `MCPServer`, moved `Image`, and changed Python model attributes to snake case. The wire names remain `inputSchema` and `isError`. This checkout uses the public v2 API with a fallback for v1. Tested with Python 3.12.9 and 3.14.0, MCP and mcp-types 2.4.1, Pydantic 2.14.4, wolframclient 1.4.0 and Wolfram 15.0.1. Existing SDK 1.25.0 installations can use the legacy handshake. The MCP protocol negotiated with the client is independent of the addon protocol.

Choose your editor below. First, get the **absolute path** to the repository:
```bash
pwd
```
*(Replace `/YOUR/PATH/TO/mathematica-mcp` in the examples below with this output)*

#### Claude Desktop

**Config file location:**
| Platform | Path |
|----------|------|
| macOS | `~/Library/Application Support/Claude/claude_desktop_config.json` |
| Windows | `%APPDATA%\Claude\claude_desktop_config.json` |
| Linux | `~/.config/Claude/claude_desktop_config.json` |

Add to your config:
```json
{
  "mcpServers": {
    "mathematica": {
      "command": "/ABSOLUTE/PATH/TO/uv",
      "args": ["--directory", "/YOUR/PATH/TO/mathematica-mcp", "run", "mathematica-mcp-full"]
    }
  }
}
```

> **Note:** GUI apps like Claude Desktop may not inherit your shell `PATH`. Use the absolute path from `which uv`, or run `uvx mathematica-mcp-full setup claude-desktop` and let the installer write the resolved path for you.

#### Cursor

**Config file:** `~/.cursor/mcp.json`

```json
{
  "mcpServers": {
    "mathematica": {
      "command": "/ABSOLUTE/PATH/TO/uv",
      "args": ["--directory", "/YOUR/PATH/TO/mathematica-mcp", "run", "mathematica-mcp-full"]
    }
  }
}
```

Or use the UI: **Settings > Features > MCP > Add New MCP Server**

#### VS Code

> **Note:** VS Code MCP requires [GitHub Copilot Chat](https://marketplace.visualstudio.com/items?itemName=GitHub.copilot-chat) extension.

**Config file:** `~/.vscode/mcp.json`

```json
{
  "servers": {
    "mathematica": {
      "type": "stdio",
      "command": "/ABSOLUTE/PATH/TO/uv",
      "args": ["--directory", "/YOUR/PATH/TO/mathematica-mcp", "run", "mathematica-mcp-full"]
    }
  }
}
```

> **Note**: VS Code uses `"servers"` (not `"mcpServers"`) and requires `"type": "stdio"`.

#### OpenAI Codex CLI

**Config file:** `~/.codex/config.toml`

```toml
[mcp_servers.mathematica]
command = "/ABSOLUTE/PATH/TO/uv"
args = ["--directory", "/YOUR/PATH/TO/mathematica-mcp", "run", "mathematica-mcp-full"]
```

Or use the CLI:
```bash
codex mcp add mathematica -- uv --directory /YOUR/PATH/TO/mathematica-mcp run mathematica-mcp-full
```

#### Google Gemini CLI

**Config file:** `~/.gemini/settings.json`

```json
{
  "mcpServers": {
    "mathematica": {
      "command": "/ABSOLUTE/PATH/TO/uv",
      "args": ["--directory", "/YOUR/PATH/TO/mathematica-mcp", "run", "mathematica-mcp-full"]
    }
  }
}
```

Or use the CLI:
```bash
gemini mcp add mathematica -- uv --directory /YOUR/PATH/TO/mathematica-mcp run mathematica-mcp-full
```

#### Claude Code (CLI)

**Config file:** `~/.claude.json`

```json
{
  "mcpServers": {
    "mathematica": {
      "command": "/ABSOLUTE/PATH/TO/uv",
      "args": ["--directory", "/YOUR/PATH/TO/mathematica-mcp", "run", "mathematica-mcp-full"]
    }
  }
}
```

Or use the CLI:
```bash
claude mcp add mathematica --scope user -- uv --directory /YOUR/PATH/TO/mathematica-mcp run mathematica-mcp-full
```

### Step 5: Install Project Guidance (Recommended)

For Claude Code or Codex, install agent-specific guidance files so the AI knows to use MCP tools directly:

```bash
# Claude Code - installs CLAUDE.md + .claude/commands/mathematica.md
uvx mathematica-mcp-full setup claude-code --project-dir .

# Codex - installs AGENTS.md
uvx mathematica-mcp-full setup codex --project-dir .
```

These files add client-specific rules, keyword tables, and workflow examples. The MCP server's built-in instructions already carry universal defaults and anti-patterns, so the project guidance files stay short and additive.

### Step 6: Restart Your Editor

Restart your editor to load the MCP server. Look for the MCP indicator (e.g., hammer icon in Claude Desktop).

### Execution Styles

Once set up, use keywords like "calculate", "plot", "new notebook", or "interactive" in your prompts to control where results appear. See the [LLM Guidance System](technical-reference.md#llm-guidance-system) for the full keyword table and examples.

---

## Troubleshooting

### "Addon directory not found" error with uvx
If you see this error after updating, clear the uvx cache:
```bash
uv cache clean mathematica-mcp-full
uvx mathematica-mcp-full setup <your-client>
```

Or force reinstall:
```bash
uvx --reinstall mathematica-mcp-full setup <your-client>
```

### Server didn't start automatically
Manually start it in any Mathematica notebook:
```mathematica
Needs["MathematicaMCP`"]
StartMCPServer[]
```

### Port already in use
Change the port in Mathematica:
```mathematica
MathematicaMCP`Private`$MCPPort = 9882;
RestartMCPServer[]
```
Then set the environment variable for the Python client:
```bash
export MATHEMATICA_PORT=9882
```

### Addon out of date after package update
After updating the Python package, the running Mathematica session still serves old addon code. Run `RestartMCPServer[]` in Mathematica (or `Get["...MathematicaMCP.wl"]; StartMCPServer[]` for a full reload). See [Troubleshooting](technical-reference.md#addon-changes-not-taking-effect-after-update) for details.

### wolframscript not found
See [Add wolframscript to PATH](#add-wolframscript-to-path) above.

### MCP client can't connect
1. Verify Mathematica is running with the addon loaded
2. Check the absolute path in your client config is correct
3. Ensure no firewall is blocking port 9881

---

## Advanced Configuration

### Tool Profiles

Control which tools are exposed by selecting a profile:

| Profile | Tools | Best For |
|---------|-------|----------|
| `lean` (default) | 12 | Consolidated tools, minimal context; extend via `MATHEMATICA_TOOLSETS` |
| `classic` | ~82 | The complete pre-1.0 surface (alias: `full`) |
| `math` | ~28 | Pure computation, no notebook features |
| `notebook` | ~48 | Computation + notebook reading + `create_notebook` |

**During setup** (writes profile to client config):
```bash
uvx mathematica-mcp-full setup claude-desktop --profile notebook
```

**Via environment variable**:
```bash
export MATHEMATICA_PROFILE=notebook
```

See the [Technical Reference](technical-reference.md#tool-profiles) for details on what each profile includes.

**Opt-in extras for `lean`** - add tool groups without switching to `classic` (comma-separated; can only add tools, never remove the 12 core ones):
```bash
export MATHEMATICA_TOOLSETS=data_io,graphics_plus,cloud,debug,notebook_files,notebook_edit,symbols,math_aliases,repository,async_jobs,cache
```

### Streamable HTTP (HTTP server mode)

By default `python -m mathematica_mcp` serves MCP over **stdio**. To run a persistent local HTTP server that clients connect to by URL, use **Streamable HTTP**:

```powershell
.\.venv\Scripts\python.exe -m mathematica_mcp serve-http --host 127.0.0.1 --port 8765
```

Endpoint: `http://127.0.0.1:8765/mcp`; unauthenticated health check: `http://127.0.0.1:8765/healthz`. The server runs until stopped (`Ctrl+C` / SIGINT / SIGTERM exits cleanly with code `0` after running the same kernel cleanup lifespan as stdio).

Key settings (environment variable / CLI flag):

| Setting | Env | Flag | Default |
|---|---|---|---|
| Bind host | `MATHEMATICA_HTTP_HOST` | `--host` | `127.0.0.1` (non-loopback requires token) |
| Bind port | `MATHEMATICA_HTTP_PORT` | `--port` | `8765` (`0` = ephemeral port) |
| Endpoint path | `MATHEMATICA_HTTP_PATH` | `--path` | `/mcp` |
| Bearer token | `MATHEMATICA_HTTP_TOKEN` | `--token` | unset (empty = no auth on loopback) |
| Stateless sessions | `MATHEMATICA_HTTP_STATELESS` | `--stateless` / `--no-stateless` | `false` |
| JSON responses | `MATHEMATICA_HTTP_JSON_RESPONSE` | `--json-response` | `false` |
| Session idle timeout | `MATHEMATICA_HTTP_SESSION_IDLE_TIMEOUT` | `--session-idle-timeout` | `1800` seconds (`0`/`none` disables) |

You can also start HTTP without a subcommand by setting `MATHEMATICA_TRANSPORT=http` (or `streamable-http`) in the environment.

Example `mcpServers` entry for HTTP-capable clients:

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

(Omit `headers` when no token is configured.) For DSH, use a `transport: streamable-http` row with `url: http://127.0.0.1:8765/mcp`; for Codex, use `url = "..."` plus `bearer_token_env_var` or `http_headers`. Full DSH/Claude/Codex examples and lifecycle semantics are in [README - Streamable HTTP](../README.md#streamable-http-http-transport).

**Notes:** unlike stdio (one Python server process and backend kernel per client), one HTTP server process shares one backend kernel/addon connection across all HTTP sessions. Closing one HTTP session never shuts down the server or other sessions; kernel variables remain shared (`session_id` selects notebook windows).

### Runtime Tuning

| Variable | Default | Description |
|----------|---------|-------------|
| `MATHEMATICA_KERNEL_IDLE_TIMEOUT` | `1800` | Seconds of inactivity before the persistent kernel shuts down (restarts on the next call); `0` disables |
| `MATHEMATICA_MAX_OUTPUT_CHARS` | `4000` | Output cap per response (minimum 500); the remainder is paged via the returned `cursor` |

### Routing Memory

Opt-in aggregate routing statistics for code evaluation (`evaluate` on lean, `execute_code` on classic). No code or expressions are stored - only transport success rates, latency histograms, and error family frequencies.

```bash
export MATHEMATICA_ROUTING_MEMORY=observe   # aggregate stats only
# or
export MATHEMATICA_ROUTING_MEMORY=advise    # + routing hints + enables routing action
export MATHEMATICA_ROUTING_ACTION=compute_cli_skip  # optional: skip failing addon_cli transport
```

See the [Technical Reference](technical-reference.md#intelligent-routing--observability) for details.

### Setup Flags

| Flag | Description |
|------|-------------|
| `--profile {lean,classic,math,notebook,full}` | Set the tool profile in the client config |
| `--skip-addon` | Skip Mathematica addon installation |
| `--local` | Use local path instead of `uvx` (for development) |
| `--project-dir PATH` | Install additive agent guidance files (CLAUDE.md hint for Claude Code, AGENTS.md for Codex) |
| `--with-official` | Also add the official Wolfram Local MCP server (requires the `MCPServer` paclet) to the client config so it runs beside this one |

### Session Isolation

`session_id` routes output to a per-session notebook window (each session gets its own notebook):
```python
evaluate(code="x = 5", session_id="notebook1")   # writes into notebook1's window
evaluate(code="x = 10", session_id="notebook2")  # writes into notebook2's window
```

Note: `session_id` alone does **not** isolate variables; both calls above share the kernel's `Global\`` context. Variable isolation requires the classic profile's `isolate_context=True` (next section).

### Context Isolation (classic profile)

On the `classic` profile, `execute_code` accepts `isolate_context=True` to keep variables separate per session:
```python
execute_code(code="myVar = 42", session_id="session1", isolate_context=True)
```

### Authentication Token (Optional)

Set `MATHEMATICA_MCP_TOKEN` environment variable for secure connections to the Mathematica addon TCP socket (port 9881). Note this is separate from `MATHEMATICA_HTTP_TOKEN`, which authenticates MCP clients to the Streamable HTTP listener when running `serve-http`:
```bash
export MATHEMATICA_MCP_TOKEN="your-secret-token"
```

### Deterministic Execution (classic profile)

On the `classic` profile, `execute_code` accepts a seed for reproducible random results:
```python
execute_code(code="RandomReal[]", deterministic_seed=12345)
```
