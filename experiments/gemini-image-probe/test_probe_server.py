"""Local Streamable HTTP wire and isolation tests; no external services."""

import base64
import json
import re
import struct
import zlib
from contextlib import contextmanager

import probe_server as probe
import pytest
from starlette.testclient import TestClient

BASE_URL = "http://127.0.0.1:18765"
ACCEPT = "application/json, text/event-stream"
FORMATS = [
    "image_png",
    "base64_text",
    "data_uri_text",
    "markdown_data_uri",
    "json_base64_text",
    "embedded_png",
    "text_control",
]
TOOL = "image_format_probe"
FIXED_ID = "abcdeffedcba"
FIXED_DIGITS = "9071426"
CONTROL_DIGITS = "5032814"
DATA_URI = "data:image/png;base64,"


def _rpc(client, method, params=None):
    body = {"jsonrpc": "2.0", "id": 1, "method": method}
    if params is not None:
        body["params"] = params
    response = client.post("/mcp", json=body)
    assert response.status_code == 200, response.text
    assert response.headers["Content-Type"].startswith("application/json")
    assert "mcp-session-id" not in response.headers
    assert len(response.content) < 2048
    message = response.json()
    assert message["id"] == 1
    assert message["jsonrpc"] == "2.0"
    return message


def _call(client, format_name):
    return _rpc(client, "tools/call", {"name": TOOL, "arguments": {"format": format_name}})["result"]


@contextmanager
def _connected(version="2025-11-25", **kwargs):
    with TestClient(probe.build_app(**kwargs), base_url=BASE_URL, headers={"Accept": ACCEPT}) as client:
        result = _rpc(
            client,
            "initialize",
            {"protocolVersion": version, "capabilities": {}, "clientInfo": {"name": "probe-tests", "version": "1"}},
        )["result"]
        assert result["protocolVersion"] == version
        assert result["serverInfo"]["name"] == "gemini-image-probe"
        assert set(result["capabilities"]) == {"tools"}
        client.headers["MCP-Protocol-Version"] = version
        ready = client.post("/mcp", json={"jsonrpc": "2.0", "method": "notifications/initialized"})
        assert ready.status_code == 202 and not ready.content
        yield client


def _png_chunks(png):
    assert png[:8] == b"\x89PNG\r\n\x1a\n"
    offset = 8
    chunks = {}
    while offset < len(png):
        length, kind = struct.unpack_from("!I4s", png, offset)
        start = offset + 8
        end = start + length
        data = png[start:end]
        assert zlib.crc32(kind + data) == struct.unpack_from("!I", png, end)[0]
        assert kind not in chunks
        chunks[kind] = data
        offset = end + 4
    assert offset == len(png)
    assert list(chunks) == [b"IHDR", b"IDAT", b"IEND"]
    assert chunks[b"IEND"] == b""
    return chunks


@pytest.mark.parametrize("version", ["2025-03-26", "2025-06-18", "2025-11-25"])
def test_wire_formats_are_independent_and_decode_to_identical_png(version):
    challenges = iter([(FIXED_ID, FIXED_DIGITS)] * 6 + [(FIXED_ID, CONTROL_DIGITS)])
    with _connected(version, draw_challenge=lambda: next(challenges)) as client:
        tools = _rpc(client, "tools/list")["result"]["tools"]
        assert len(tools) == 1
        tool = tools[0]
        assert tool["name"] == TOOL
        assert tool["annotations"] == {"readOnlyHint": True, "openWorldHint": False}
        assert tool["inputSchema"] == {
            "type": "object",
            "properties": {"format": {"type": "string", "enum": FORMATS}},
            "required": ["format"],
            "additionalProperties": False,
        }
        assert "outputSchema" not in tool
        images = []
        for format_name in FORMATS:
            result = _call(client, format_name)
            assert result["isError"] is False
            assert "structuredContent" not in result
            blocks = result["content"]
            envelope = f"challenge_id={FIXED_ID}; format={format_name}"
            assert FIXED_DIGITS not in json.dumps(result)
            if format_name == "image_png":
                image, control = blocks
                assert image == {"type": "image", "mimeType": "image/png", "data": image["data"]}
                assert control == {"type": "text", "text": envelope}
                blob = image["data"]
            elif format_name == "embedded_png":
                resource, control = blocks
                assert resource == {
                    "type": "resource",
                    "resource": {
                        "uri": f"urn:gemini-image-probe:{FIXED_ID}",
                        "mimeType": "image/png",
                        "blob": resource["resource"]["blob"],
                    },
                }
                assert control == {"type": "text", "text": envelope}
                blob = resource["resource"]["blob"]
            else:
                (block,) = blocks
                assert block == {"type": "text", "text": block["text"]}
                if format_name == "json_base64_text":
                    payload = json.loads(block["text"])
                    assert payload == {
                        "challenge_id": FIXED_ID,
                        "format": format_name,
                        "mimeType": "image/png",
                        "data": payload["data"],
                    }
                    blob = payload["data"]
                elif format_name == "text_control":
                    assert block["text"] == f"{envelope}\nControl digits: {CONTROL_DIGITS}"
                    continue
                else:
                    header, carrier = block["text"].split("\n")
                    assert header == envelope
                    if format_name == "markdown_data_uri":
                        assert carrier.startswith("![Probe image](") and carrier.endswith(")")
                        carrier = carrier.removeprefix("![Probe image](").removesuffix(")")
                    if format_name in {"data_uri_text", "markdown_data_uri"}:
                        prefix, blob = carrier.split(",")
                        assert prefix + "," == DATA_URI
                    else:
                        blob = carrier
            assert re.fullmatch(r"[A-Za-z0-9+/]+={0,2}", blob)
            img = base64.b64decode(blob, validate=True)
            assert len(img) < 384
            images.append(img)
        assert len(images) == 6 and len(set(images)) == 1
        _png_chunks(images[0])


def test_png_draws_only_black_marker_pixels_on_white_without_metadata():
    png = probe.render_png(FIXED_DIGITS)
    assert FIXED_DIGITS.encode() not in png
    chunks = _png_chunks(png)
    assert struct.unpack("!IIBBBBB", chunks[b"IHDR"]) == (408, 88, 1, 0, 0, 0, 0)
    pixels = zlib.decompress(chunks[b"IDAT"])
    assert len(pixels) == 88 * 52
    rows = [pixels[i : i + 52] for i in range(0, len(pixels), 52)]
    assert all(row[0] == 0 and row[1:3] == row[-2:] == b"\xff\xff" for row in rows)
    assert all(row[1:] == b"\xff" * 51 for row in rows[:16] + rows[-16:])
    # Independently match the first rendered digit (9), including its 8x8 strokes.
    strokes = [".###.", "#...#", "#...#", ".####", "....#", "....#", ".###."]
    for i, stroke in enumerate(strokes):
        expected = bytes(0 if pixel == "#" else 255 for pixel in stroke)
        assert all(row[3:8] == expected for row in rows[16 + i * 8 : 24 + i * 8])
    assert probe.render_png("9011426") != png
    with pytest.raises(ValueError):
        probe.render_png("９071426")


def test_live_challenges_are_fresh_even_across_carriers_and_control():
    receipts = []
    with _connected(receipt=receipts.append) as client:
        for format_name in [*FORMATS, "image_png"]:
            result = _call(client, format_name)
            assert result["isError"] is False
            entry = receipts[-1]
            assert set(entry) == {"challenge_id", "format", "expected"}
            assert entry["format"] == format_name
            assert re.fullmatch(r"[0-9a-f]{32}", entry["challenge_id"])
            assert re.fullmatch(r"[1-9][0-9]{6}", entry["expected"])
            wire = json.dumps(result)
            assert entry["challenge_id"] in wire
            assert (entry["expected"] in wire) == (format_name == "text_control")
    assert len(receipts) == 8
    assert len({entry["challenge_id"] for entry in receipts}) == 8
    assert len({entry["expected"] for entry in receipts}) == 8


def test_challenge_generator_retries_duplicate_and_stops_at_budget(monkeypatch):
    monkeypatch.setattr(probe, "MAX_TRIALS", 2)
    draws = iter([0, 0, 8_999_999])
    monkeypatch.setattr(probe.secrets, "randbelow", lambda _: next(draws))
    draw = probe._challenge_source()
    assert draw()[1] == "1000000"
    assert draw()[1] == "9999999"
    assert draw() is None


def test_invalid_calls_are_not_echoed_and_never_make_receipts():
    receipts = []
    forbidden = "D:/probe-private/receipts.jsonl"
    with _connected(receipt=receipts.append) as client:
        invalid = (
            None,
            {},
            {"path": forbidden},
            {"format": forbidden},
            {"format": ["image_png"]},
            {"format": "image_png", "path": forbidden},
        )
        for args in invalid:
            result = _rpc(client, "tools/call", {"name": TOOL, "arguments": args})["result"]
            assert result["isError"] is True
            assert result["content"] == [{"type": "text", "text": "Expected one allowed format and no other arguments"}]
        unknown = _rpc(client, "tools/call", {"name": forbidden})["result"]
        assert unknown["isError"] is True
        assert unknown["content"] == [{"type": "text", "text": "Unknown tool"}]
        assert _rpc(client, "resources/list")["error"]["code"] == -32601
        assert _rpc(client, "resources/read", {"uri": "urn:gemini-image-probe:example"})["error"]["code"] == -32601
    assert receipts == []


def test_transport_limits_and_forbids_nonlocal_headers():
    with _connected() as client:
        assert client.get("/healthz").json() == {"status": "ok"}
        assert client.get("/mcp").status_code == 405
        assert client.delete("/mcp").status_code == 405
        assert client.post("/mcp/").status_code == 404
        for path in ("/", "/answers", "/receipts", "/receipts.jsonl"):
            assert client.get(path).status_code == 404
        body = {"jsonrpc": "2.0", "method": "tools/list", "id": 2}
        assert client.post("/mcp", json=body, headers={"Host": "not-local.invalid"}).status_code == 421
        assert client.post("/mcp", json=body, headers={"Origin": "https://not-local.invalid"}).status_code == 403
        large = b" " * (probe.MAX_REQUEST_BYTES + 1)
        response = client.post("/mcp", content=large, headers={"Content-Type": "application/json"})
        assert response.status_code == 413


def test_receipt_failure_is_sanitized_and_stdout_has_only_the_local_fields(capsys):
    def broken_receipt(_entry):
        raise OSError("D:/probe-private/receipts.jsonl")

    def fixed():
        return FIXED_ID, FIXED_DIGITS

    with _connected(receipt=broken_receipt, draw_challenge=fixed) as client:
        result = _call(client, "image_png")
        assert result["isError"] is True
        assert result["content"] == [{"type": "text", "text": "Could not record the local receipt"}]
    with _connected(receipt=probe._stdout_receipt, draw_challenge=fixed) as client:
        _call(client, "image_png")
    captured = capsys.readouterr()
    assert len(captured.out.splitlines()) == 1
    assert json.loads(captured.out) == {"challenge_id": FIXED_ID, "format": "image_png", "expected": FIXED_DIGITS}
