"""Source-only bridge patch and proxy-header tests; no listener, config, or OAuth files."""

import hashlib
import runpy
import sys
from email.message import Message
from pathlib import Path
from types import ModuleType
from unittest.mock import Mock, patch

import pytest

TESTS = Path(__file__).resolve().parent
PATCHER = TESTS.parent / "scripts" / "windows" / "patch_gemini_bridge_screenshot.py"
SOURCE = (TESTS / "fixtures" / "gemini_bridge_server.py.txt").read_text(encoding="utf-8").encode("utf-8")
patcher = runpy.run_path(str(PATCHER))


def _digest(data):
    return hashlib.sha256(data).hexdigest()


@pytest.mark.parametrize("source", [SOURCE, b"\xef\xbb\xbf" + SOURCE.replace(b"\n", b"\r\n")], ids=["lf", "bom-crlf"])
def test_check_apply_rollback_are_byte_exact_and_idempotent(tmp_path, capsys, source):
    path = tmp_path / "server.py"
    path.write_bytes(source)
    original_digest = _digest(source)
    patched = patcher["preview"](source)[1]
    patched_digest = _digest(patched)
    main = patcher["main"]

    assert main(["check", str(path)]) == 0
    assert capsys.readouterr().out.strip() == f"unpatched sha256={original_digest} patched_sha256={patched_digest}"
    assert path.read_bytes() == source
    assert main(["apply", str(path), "--expect-sha256", original_digest.upper()]) == 0
    assert path.read_bytes() == patched
    assert (b"\r\n" in patched) == (b"\r\n" in source)
    assert patched.startswith(b"\xef\xbb\xbf") == source.startswith(b"\xef\xbb\xbf")
    assert main(["apply", str(path), "--expect-sha256", patched_digest]) == 0
    assert capsys.readouterr().out.strip().endswith("(unchanged)")
    assert main(["rollback", str(path), "--expect-sha256", patched_digest]) == 0
    assert path.read_bytes() == source
    assert main(["rollback", str(path), "--expect-sha256", original_digest]) == 0
    assert list(tmp_path.iterdir()) == [path]


def test_unexpected_preimage_fails_without_writing(tmp_path, capsys):
    path = tmp_path / "server.py"
    path.write_bytes(SOURCE)
    assert patcher["main"](["apply", str(path), "--expect-sha256", "0" * 64]) == 1
    assert "expected preimage" in capsys.readouterr().err
    with pytest.raises(SystemExit) as exc:
        patcher["main"](["apply", str(path)])
    assert exc.value.code == 2
    assert path.read_bytes() == SOURCE
    assert list(tmp_path.iterdir()) == [path]


@pytest.mark.parametrize(
    "original,changed",
    [
        (b'not STORE.verify_token(self.headers.get("Authorization"))', b"True"),
        (b'127.0.0.1", 8765', b'127.0.0.1", 18765'),
        (b"        # The Google bridge", b"        # A drifted anchor for the bridge"),
        (b'MCP_RESULT_FORMAT_HEADER = "x-mathematica-mcp-result-format"', b'x = "x-mathematica-mcp-result-format"'),
    ],
)
def test_source_shape_drift_leaves_anchored_preimage_unchanged(tmp_path, original, changed):
    path = tmp_path / "server.py"
    source = SOURCE.replace(original, changed, 1)
    assert source != SOURCE
    path.write_bytes(source)
    assert patcher["main"](["apply", str(path), "--expect-sha256", _digest(source)]) == 1
    assert path.read_bytes() == source
    assert list(tmp_path.iterdir()) == [path]


@pytest.fixture
def patched_bridge(tmp_path):
    server = tmp_path / "server.py"
    server.write_bytes(patcher["preview"](SOURCE)[1])
    oauth = ModuleType("oauth_store")
    oauth.OAuthStore = Mock()
    with patch.dict(sys.modules, {"oauth_store": oauth}):
        return runpy.run_path(str(server), run_name="synthetic_bridge")


def test_bridge_authenticates_and_replaces_all_case_variants(patched_bridge):
    bridge = patched_bridge
    bridge["STORE"].verify_token.return_value = True
    headers = Message()
    headers["Authorization"] = "Bearer fixture"
    headers["X-MATHEMATICA-MCP-SCREENSHOT-FORMAT"] = "spoofed"
    headers["x-Mathematica-McP-Screenshot-Format"] = "also-spoofed"
    headers["X-MATHEMATICA-MCP-RESULT-FORMAT"] = "wrong"
    headers["Host"] = "fixture.invalid"
    headers["Mcp-Session-Id"] = "fixture-session"
    handler = Mock(headers=headers, command="POST")
    handler._read_body_bytes.return_value = b'{"method":"tools/call"}'
    with patch("http.client.HTTPConnection") as connect:
        bridge["Handler"]._handle_mcp(handler, "/mcp", "")
    bridge["STORE"].verify_token.assert_called_once_with("Bearer fixture")
    connect.assert_called_once_with("127.0.0.1", 8765, timeout=600)
    connect.return_value.request.assert_called_once_with(
        "POST",
        "/mcp",
        body=handler._read_body_bytes.return_value,
        headers={
            "Mcp-Session-Id": "fixture-session",
            "x-mathematica-mcp-result-format": "text-content",
            "x-mathematica-mcp-screenshot-format": "embedded-resource",
            "Accept-Encoding": "identity",
            "Connection": "close",
        },
    )


def test_bridge_does_not_forward_anonymous_requests_with_either_selector(patched_bridge):
    bridge = patched_bridge
    bridge["STORE"].verify_token.return_value = False
    handler = Mock(
        headers={
            "X-Mathematica-MCP-Result-Format": "text-content",
            "X-Mathematica-MCP-Screenshot-Format": "embedded-resource",
        },
        command="POST",
    )
    handler._public_url.return_value = "https://fixture.invalid"
    with patch("http.client.HTTPConnection") as connect:
        bridge["Handler"]._handle_mcp(handler, "/mcp", "")
    bridge["STORE"].verify_token.assert_called_once_with(None)
    connect.assert_not_called()
    handler._read_body_bytes.assert_not_called()
    assert handler._send_json.call_args.args[:2] == (401, {"error": "unauthorized"})
