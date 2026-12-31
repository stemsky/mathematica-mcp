"""Public high-level server and media types for MCP Python SDK 2 and 1."""

try:
    from mcp.server.mcpserver import Context, Image, MCPServer
    from mcp.server.mcpserver.exceptions import ToolError
except ModuleNotFoundError as exc:
    # Existing SDK 1 installs still work. Do not hide broken SDK 2 dependencies.
    if exc.name != "mcp.server.mcpserver":
        raise
    from mcp.server.fastmcp import Context, Image
    from mcp.server.fastmcp import FastMCP as MCPServer
    from mcp.server.fastmcp.exceptions import ToolError

__all__ = ["Context", "MCPServer", "Image", "ToolError"]
