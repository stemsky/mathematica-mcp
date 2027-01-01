"""An isolated, loopback-only MCP upstream for testing Gemini image carriers."""

from __future__ import annotations

import argparse
import base64
import json
import secrets
import struct
import zlib
from collections.abc import Callable

import uvicorn
from mcp import types
from mcp.server.lowlevel import Server
from mcp.server.transport_security import TransportSecuritySettings
from starlette.applications import Starlette
from starlette.requests import Request
from starlette.responses import JSONResponse
from starlette.routing import Route

HOST = "127.0.0.1"
DEFAULT_PORT = 18765
MAX_REQUEST_BYTES = 8192
MAX_TRIALS = 4096
TOOL_NAME = "image_format_probe"
FORMATS = (
    "image_png",
    "base64_text",
    "data_uri_text",
    "markdown_data_uri",
    "json_base64_text",
    "embedded_png",
    "text_control",
)
MIME = "image/png"
PNG_SIGNATURE = b"\x89PNG\r\n\x1a\n"
DATA_URI_PREFIX = f"data:{MIME};base64,"
MARKDOWN_ALT = "Probe image"

# Five columns by seven rows; one source pixel fills an 8x8 square on the PNG.
DIGITS = (
    (0b01110, 0b10001, 0b10001, 0b10001, 0b10001, 0b10001, 0b01110),
    (0b00100, 0b01100, 0b00100, 0b00100, 0b00100, 0b00100, 0b01110),
    (0b01110, 0b10001, 0b00001, 0b00110, 0b01000, 0b10000, 0b11111),
    (0b11110, 0b00001, 0b00001, 0b01110, 0b00001, 0b00001, 0b11110),
    (0b00010, 0b00110, 0b01010, 0b10010, 0b11111, 0b00010, 0b00010),
    (0b11111, 0b10000, 0b10000, 0b11110, 0b00001, 0b00001, 0b11110),
    (0b01110, 0b10000, 0b10000, 0b11110, 0b10001, 0b10001, 0b01110),
    (0b11111, 0b00001, 0b00010, 0b00100, 0b01000, 0b01000, 0b01000),
    (0b01110, 0b10001, 0b10001, 0b01110, 0b10001, 0b10001, 0b01110),
    (0b01110, 0b10001, 0b10001, 0b01111, 0b00001, 0b00001, 0b01110),
)


def _chunk(kind: bytes, data: bytes) -> bytes:
    return struct.pack("!I", len(data)) + kind + data + struct.pack("!I", zlib.crc32(kind + data))


def render_png(digits: str) -> bytes:
    """Render only the marker pixels, with no metadata or untrusted input."""
    if len(digits) != 7 or not digits.isascii() or not digits.isdecimal():
        raise ValueError("Expected seven ASCII digits")
    glyphs = [DIGITS[int(digit)] for digit in digits]
    paper = b"\xff\xff"  # Two cells of margin or spacing.
    width = (2 * len(paper) + 5 * len(glyphs) + len(paper) * (len(glyphs) - 1)) * 8
    height = (7 + 2 * len(paper)) * 8
    blank = (b"\x00" + b"\xff" * (width // 8)) * (len(paper) * 8)
    rows = [blank]
    for line in zip(*glyphs, strict=True):
        blocks = (bytes(0 if glyph & mask else 255 for mask in (16, 8, 4, 2, 1)) for glyph in line)
        rows.append((b"\x00" + paper + paper.join(blocks) + paper) * 8)
    rows.append(blank)
    header = struct.pack("!IIBBBBB", width, height, 1, 0, 0, 0, 0)
    return (
        PNG_SIGNATURE
        + _chunk(b"IHDR", header)
        + _chunk(b"IDAT", zlib.compress(b"".join(rows), level=9))
        + _chunk(b"IEND", b"")
    )


def _text(text: str) -> types.TextContent:
    return types.TextContent(type="text", text=text)


def _content(format_name: str, challenge_id: str, digits: str) -> list[types.ContentBlock]:
    envelope = f"challenge_id={challenge_id}; format={format_name}"
    if format_name == "text_control":
        return [_text(f"{envelope}\nControl digits: {digits}")]
    blob = base64.b64encode(render_png(digits)).decode("ascii")
    if format_name == "image_png":
        return [types.ImageContent(type="image", data=blob, mimeType=MIME), _text(envelope)]
    if format_name == "embedded_png":
        resource = types.EmbeddedResource(
            type="resource",
            resource=types.BlobResourceContents(uri=f"urn:gemini-image-probe:{challenge_id}", mimeType=MIME, blob=blob),
        )
        return [resource, _text(envelope)]
    if format_name == "json_base64_text":
        payload = {"challenge_id": challenge_id, "format": format_name, "mimeType": MIME, "data": blob}
        return [_text(json.dumps(payload, separators=(",", ":")))]
    if format_name == "base64_text":
        payload_text = blob
    elif format_name == "data_uri_text":
        payload_text = DATA_URI_PREFIX + blob
    elif format_name == "markdown_data_uri":
        payload_text = f"![{MARKDOWN_ALT}]({DATA_URI_PREFIX}{blob})"
    else:
        raise ValueError("Unsupported format")
    return [_text(f"{envelope}\n{payload_text}")]


def _challenge_source() -> Callable[[], tuple[str, str] | None]:
    issued: set[str] = set()

    def draw() -> tuple[str, str] | None:
        if len(issued) >= MAX_TRIALS:
            return None
        digits = str(1_000_000 + secrets.randbelow(9_000_000))
        while digits in issued:
            digits = str(1_000_000 + secrets.randbelow(9_000_000))
        issued.add(digits)
        challenge_id = secrets.token_hex(16)
        while digits in challenge_id:
            challenge_id = secrets.token_hex(16)
        return challenge_id, digits

    return draw


def _error(message: str) -> types.CallToolResult:
    return types.CallToolResult(content=[_text(message)], isError=True)


async def _health(_: Request) -> JSONResponse:
    return JSONResponse({"status": "ok"}, headers={"Cache-Control": "no-store"})


def build_app(
    *,
    receipt: Callable[[dict[str, str]], None] | None = None,
    draw_challenge: Callable[[], tuple[str, str] | None] | None = None,
) -> Starlette:
    draw = draw_challenge or _challenge_source()
    tool = types.Tool(
        name=TOOL_NAME,
        description=(
            "Return a fresh seven-digit probe in exactly one requested carrier. "
            "If you can read the digits, transcribe them; otherwise say unreadable. "
            "The challenge ID is only for correlation."
        ),
        inputSchema={
            "type": "object",
            "properties": {"format": {"type": "string", "enum": list(FORMATS)}},
            "required": ["format"],
            "additionalProperties": False,
        },
        annotations=types.ToolAnnotations(readOnlyHint=True, openWorldHint=False),
    )

    async def list_tools(_ctx, _params) -> types.ListToolsResult:
        return types.ListToolsResult(tools=[tool])

    async def call_tool(_ctx, params: types.CallToolRequestParams) -> types.CallToolResult:
        if params.name != TOOL_NAME:
            return _error("Unknown tool")
        args = params.arguments or {}
        format_name = args.get("format")
        if len(args) != 1 or not isinstance(format_name, str) or format_name not in FORMATS:
            return _error("Expected one allowed format and no other arguments")
        challenge = draw()
        if challenge is None:
            return _error("Probe trial limit reached; restart the local probe")
        challenge_id, digits = challenge
        content = _content(format_name, challenge_id, digits)
        if receipt is not None:
            try:
                receipt({"challenge_id": challenge_id, "format": format_name, "expected": digits})
            except (OSError, ValueError):
                return _error("Could not record the local receipt")
        return types.CallToolResult(content=content)

    server = Server("gemini-image-probe", version="0.1.0", on_list_tools=list_tools, on_call_tool=call_tool)
    app = server.streamable_http_app(
        streamable_http_path="/mcp",
        stateless_http=True,
        json_response=True,
        max_request_body_size=MAX_REQUEST_BYTES,
        transport_security=TransportSecuritySettings(
            allowed_hosts=[HOST, f"{HOST}:*", "localhost", "localhost:*"],
        ),
        custom_starlette_routes=[Route("/healthz", _health, methods=["GET"])],
    )
    app.router.redirect_slashes = False
    return app


def _stdout_receipt(entry: dict[str, str]) -> None:
    print(json.dumps(entry, separators=(",", ":")), flush=True)


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--port", type=int, default=DEFAULT_PORT, help="loopback HTTP port (default: %(default)s)")
    parser.add_argument("--log-receipts", action="store_true", help="write answer receipts as local JSONL to stdout")
    args = parser.parse_args()
    if not 1 <= args.port <= 65535:
        parser.error("--port must be between 1 and 65535")
    uvicorn.run(
        build_app(receipt=_stdout_receipt if args.log_receipts else None),
        host=HOST,
        port=args.port,
        proxy_headers=False,
        access_log=False,
        ws="none",
    )


if __name__ == "__main__":
    main()
