"""Exercise the generated OAuth gateway and MCP app with no listening sockets."""

import base64
import hashlib
import http.client
import io
import json
import runpy
import tempfile
from pathlib import Path
from types import SimpleNamespace
from urllib.parse import parse_qs, urlencode, urlsplit

import prepare_gateway as gateway
import probe_server as probe
import pytest
from starlette.testclient import TestClient
from test_prepare_gateway import BRIDGE_SOURCE, FAKE_PASSWORD, NAMED_ORIGIN

FAKE_CALLBACK = "https://offline-client.invalid/callback"
FAKE_STATE = "offline-approval-state"
FAKE_VERIFIER = "offline-verifier-" * 3
PROTOCOL = "2025-11-25"


class _MemorySocket:
    def __init__(self, incoming):
        self.incoming = incoming
        self.outgoing = bytearray()

    def makefile(self, *_args):
        return io.BytesIO(self.incoming)

    def settimeout(self, _seconds):
        pass

    def sendall(self, data):
        self.outgoing.extend(data)


def _http_bytes(start_line, headers, body):
    fields = [start_line, *(f"{k}: {v}" for k, v in headers.items()), f"Content-Length: {len(body)}", "", ""]
    return "\r\n".join(fields).encode("ascii") + body


def _read_response(packet):
    response = http.client.HTTPResponse(_MemorySocket(packet))
    response.begin()
    return response


def _request(module, method, path, body=b"", headers=None):
    headers = {"Host": "127.0.0.1:18766", "Connection": "close", **(headers or {})}
    sock = _MemorySocket(_http_bytes(f"{method} {path} HTTP/1.1", headers, body))
    module["Handler"](sock, ("127.0.0.1", 0), None)
    with _read_response(sock.outgoing) as response:
        content = response.read()
        return SimpleNamespace(
            status_code=response.status,
            headers=response.headers,
            content=content,
            text=content.decode("utf-8"),
            json=lambda: json.loads(content),
        )


def _form(module, path, **fields):
    return _request(
        module, "POST", path, urlencode(fields).encode("ascii"), {"Content-Type": "application/x-www-form-urlencoded"}
    )


def _json(module, path, payload, **headers):
    return _request(module, "POST", path, json.dumps(payload).encode(), {"Content-Type": "application/json", **headers})


@pytest.fixture
def gateway_module(monkeypatch):
    names = ("server.py", "oauth_store.py")
    if any(not (BRIDGE_SOURCE / name).is_file() for name in names):
        pytest.skip("Sibling bridge source checkout is not available")
    original = {name: (BRIDGE_SOURCE / name).read_bytes() for name in names}
    with tempfile.TemporaryDirectory(prefix="gemini-gateway-integration-") as scratch:
        parent = Path(scratch)
        source = parent / "source"
        source.mkdir()
        for name, data in original.items():
            (source / name).write_bytes(data)
        with monkeypatch.context() as prepare:
            prepare.setattr(gateway.secrets, "token_urlsafe", lambda _size: FAKE_PASSWORD)
            runtime = gateway.prepare_gateway(source, parent / "runtime", NAMED_ORIGIN)
        yield runpy.run_path(str(runtime / "server.py"), run_name="offline_gateway_integration")
        assert all((source / name).read_bytes() == data for name, data in original.items())
        assert all((BRIDGE_SOURCE / name).read_bytes() == data for name, data in original.items())


def _attach_sdk(monkeypatch, upstream):
    class InMemoryUpstream:
        def __init__(self, host, port, timeout):
            assert host == "127.0.0.1" and port == 18765 and timeout > 0
            self.response = None

        def request(self, method, path, body, headers):
            names = {header.lower() for header in headers}
            assert not names & {"authorization", "x-mathematica-mcp-result-format"}
            response = upstream.request(method, path, content=body, headers=headers)
            fields = {k: v for k, v in response.headers.items() if k.lower() != "content-length"}
            packet = _http_bytes(f"HTTP/1.1 {response.status_code} {response.reason_phrase}", fields, response.content)
            self.response = _read_response(packet)

        def getresponse(self):
            return self.response

        def close(self):
            if self.response is not None:
                self.response.close()

    monkeypatch.setattr(http.client, "HTTPConnection", InMemoryUpstream)


def test_local_denial_and_successful_pkce_probe(gateway_module, monkeypatch):
    module = gateway_module
    resource_meta = "/.well-known/oauth-protected-resource"
    resource = _request(module, "GET", resource_meta).json()
    assert resource["resource"] == f"{NAMED_ORIGIN}/mcp"
    assert resource["authorization_servers"] == [NAMED_ORIGIN]
    issuer = _request(module, "GET", "/.well-known/oauth-authorization-server").json()
    assert issuer["issuer"] == NAMED_ORIGIN
    assert issuer["registration_endpoint"] == f"{NAMED_ORIGIN}/register"
    assert issuer["authorization_endpoint"] == f"{NAMED_ORIGIN}/authorize"
    assert issuer["token_endpoint"] == f"{NAMED_ORIGIN}/token"
    anonymous = _json(module, "/mcp", {"jsonrpc": "2.0", "id": 1, "method": "tools/list"})
    assert anonymous.status_code == 401
    assert anonymous.headers["WWW-Authenticate"] == f'Bearer resource_metadata="{NAMED_ORIGIN}{resource_meta}"'

    minted = iter(("offline-client", "offline-client-secret", "offline-code", "offline-access", "offline-refresh"))
    with monkeypatch.context() as oauth:
        oauth.setattr(module["_OAUTH_MODULE"].secrets, "token_urlsafe", lambda _size: next(minted))
        register = _json(module, "/register", {"client_name": "Offline client", "redirect_uris": [FAKE_CALLBACK]})
        assert register.status_code == 201
        client = register.json()
        challenge = (
            base64.urlsafe_b64encode(hashlib.sha256(FAKE_VERIFIER.encode("ascii")).digest()).rstrip(b"=").decode()
        )
        fields = {
            "client_id": client["client_id"],
            "redirect_uri": FAKE_CALLBACK,
            "state": FAKE_STATE,
            "scope": "mcp",
            "code_challenge": challenge,
            "code_challenge_method": "S256",
        }
        assert _request(module, "GET", f"/authorize?{urlencode(fields)}").status_code == 200
        denied = _form(module, "/authorize", action="deny", **fields)
        assert denied.status_code == 200 and "授权已拒绝" in denied.text
        assert "Location" not in denied.headers
        assert all(value not in denied.text for value in (FAKE_STATE, FAKE_CALLBACK, client["client_id"]))
        assert module["STORE"].auth_codes == {} and module["STORE"].data["access_tokens"] == {}
        assert module["STORE"].data["refresh_tokens"] == {}

        approved = _form(module, "/authorize", action="allow", password=FAKE_PASSWORD, **fields)
        assert approved.status_code == 302
        callback = urlsplit(approved.headers["Location"])
        assert callback._replace(query="").geturl() == FAKE_CALLBACK
        params = parse_qs(callback.query)
        assert params["state"] == [FAKE_STATE]
        token = _form(
            module,
            "/token",
            grant_type="authorization_code",
            client_id=client["client_id"],
            client_secret=client["client_secret"],
            redirect_uri=FAKE_CALLBACK,
            code=params["code"][0],
            code_verifier=FAKE_VERIFIER,
        )
        assert token.status_code == 200 and token.headers["Cache-Control"] == "no-store"

    headers = {
        "Authorization": f"Bearer {token.json()['access_token']}",
        "Accept": "application/json, text/event-stream",
        "MCP-Protocol-Version": PROTOCOL,
        "X-Mathematica-MCP-Result-Format": "text-content",
    }

    def draw_challenge():
        return "synthetic-probe-id", "1234567"

    with TestClient(probe.build_app(draw_challenge=draw_challenge), base_url="http://127.0.0.1:18765") as upstream:
        _attach_sdk(monkeypatch, upstream)

        def rpc(method, params, *, notification=False):
            payload = {"jsonrpc": "2.0", "method": method, **({"params": params} if params is not None else {})}
            if not notification:
                payload["id"] = 1
            response = _json(module, "/mcp", payload, **headers)
            assert "Mcp-Session-Id" not in response.headers
            if notification:
                assert response.status_code == 202 and not response.content
                return None
            assert response.status_code == 200
            return response.json()["result"]

        ready = rpc(
            "initialize",
            {"protocolVersion": PROTOCOL, "clientInfo": {"name": "offline", "version": "1"}, "capabilities": {}},
        )
        assert ready["protocolVersion"] == PROTOCOL and ready["serverInfo"]["name"] == "gemini-image-probe"
        rpc("notifications/initialized", None, notification=True)
        assert [item["name"] for item in rpc("tools/list", None)["tools"]] == [probe.TOOL_NAME]
        image = rpc("tools/call", {"name": probe.TOOL_NAME, "arguments": {"format": "image_png"}})
        text = rpc("tools/call", {"name": probe.TOOL_NAME, "arguments": {"format": "base64_text"}})
        assert all(not result["isError"] and "structuredContent" not in result for result in (image, text))
        assert [block["type"] for block in image["content"]] == ["image", "text"]
        assert [block["type"] for block in text["content"]] == ["text"]
        assert image["content"][0]["mimeType"] == "image/png"
        raw = base64.b64decode(image["content"][0]["data"], validate=True)
        assert raw.startswith(probe.PNG_SIGNATURE)
        assert raw == base64.b64decode(text["content"][0]["text"].splitlines()[-1], validate=True)
