"""Check or update only the production Gemini bridge's screenshot selector, without running it."""

from __future__ import annotations

import argparse
import hashlib
import os
import re
import shutil
import stat
import sys
from pathlib import Path
from tempfile import NamedTemporaryFile

_HEADERS = b'\nMCP_RESULT_FORMAT_HEADER = "x-mathematica-mcp-result-format"\n\n\n'
_PATCHED_HEADERS = _HEADERS.replace(
    b"\n\n\n", b'\nMCP_SCREENSHOT_FORMAT_HEADER = "x-mathematica-mcp-screenshot-format"\n\n\n'
)
_FORWARD = r"""    def _handle_mcp(self, raw_path, raw_query):
        if self.command != "OPTIONS" and not STORE.verify_token(self.headers.get("Authorization")):
            auth_state = "present" if self.headers.get("Authorization") else "missing"
            log_line(f"MCP 401 unauthorized ({self.command} auth={auth_state})")
            pub = self._public_url()
            self._send_json(401, {"error": "unauthorized"}, {
                "WWW-Authenticate": "Bearer resource_metadata=\"" + pub + "/.well-known/oauth-protected-resource\"",
                "Access-Control-Allow-Origin": "*",
            })
            return
        body = self._read_body_bytes() if self.command in ("POST", "PUT") else None
        upstream_path = raw_path + (("?" + raw_query) if raw_query else "")
        conn = http.client.HTTPConnection("127.0.0.1", 8765, timeout=600)
        fwd_headers = {}
        for k, v in self.headers.items():
            lk = k.lower()
            if lk in HOP_BY_HOP or lk in ("authorization", MCP_RESULT_FORMAT_HEADER):
                continue
            fwd_headers[k] = v
        # The Google bridge chooses the compatibility format for each request.
        fwd_headers[MCP_RESULT_FORMAT_HEADER] = "text-content"
        fwd_headers["Accept-Encoding"] = "identity"
""".encode("ascii")
_PATCHED_FORWARD = _FORWARD.replace(
    b'("authorization", MCP_RESULT_FORMAT_HEADER):',
    b'("authorization", MCP_RESULT_FORMAT_HEADER, MCP_SCREENSHOT_FORMAT_HEADER):',
).replace(
    b'        fwd_headers[MCP_RESULT_FORMAT_HEADER] = "text-content"\n',
    b'        fwd_headers[MCP_RESULT_FORMAT_HEADER] = "text-content"\n'
    b'        fwd_headers[MCP_SCREENSHOT_FORMAT_HEADER] = "embedded-resource"\n',
)
_HUNKS = ((_HEADERS, _PATCHED_HEADERS), (_FORWARD, _PATCHED_FORWARD))


class PatchError(ValueError):
    pass


def preview(source: bytes) -> tuple[str, bytes]:
    """Return the source's state and exact bytes for the opposite state."""
    crlf = source.count(b"\r\n")
    text = source.replace(b"\r\n", b"\n")
    if b"\r" in text or (crlf and text.count(b"\n") != crlf):
        raise PatchError("Bridge source must use consistent LF or CRLF line endings")
    counts = [(text.count(before), text.count(after)) for before, after in _HUNKS]
    marker_counts = (
        text.count(b"MCP_SCREENSHOT_FORMAT_HEADER"),
        text.lower().count(b"x-mathematica-mcp-screenshot-format"),
    )
    if counts == [(1, 0)] * len(_HUNKS) and marker_counts == (0, 0):
        state = "unpatched"
        for before, after in _HUNKS:
            text = text.replace(before, after, 1)
    elif counts == [(0, 1)] * len(_HUNKS) and marker_counts == (3, 1):
        state = "patched"
        for before, after in _HUNKS:
            text = text.replace(after, before, 1)
    else:
        raise PatchError("Bridge header or authenticated forwarding anchors have drifted; no patch applied")
    alternate = text.replace(b"\n", b"\r\n") if crlf else text
    for candidate in (source, alternate):
        try:
            compile(candidate, "<bridge source>", "exec", dont_inherit=True)
        except (SyntaxError, ValueError):
            raise PatchError("Bridge source did not pass Python syntax validation") from None
    return state, alternate


def _read_source(path: Path) -> bytes:
    if path.name.lower() != "server.py":
        raise PatchError("Pass an explicit path to the bridge server.py")
    info = path.lstat()
    reparse_point = getattr(info, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT
    if not stat.S_ISREG(info.st_mode) or reparse_point or info.st_nlink != 1:
        raise PatchError("Bridge server.py must be a regular source file, not a link")
    return path.read_bytes()


def _replace_source(path: Path, original: bytes, alternate: bytes) -> None:
    temporary = None
    try:
        with NamedTemporaryFile(dir=path.parent, prefix=f".{path.name}.", suffix=".tmp", delete=False) as output:
            temporary = Path(output.name)
            output.write(alternate)
            output.flush()
            os.fsync(output.fileno())
        shutil.copymode(path, temporary)
        if _read_source(path) != original:
            raise PatchError("Bridge source changed during the update; no patch applied")
        os.replace(temporary, path)
    finally:
        if temporary is not None:
            temporary.unlink(missing_ok=True)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("action", choices=("check", "apply", "rollback"))
    parser.add_argument("source", type=Path, help="explicit production bridge server.py path")
    parser.add_argument("--expect-sha256", help="current file SHA-256 from check; required for apply/rollback")
    args = parser.parse_args(argv)
    if args.action != "check" and not args.expect_sha256:
        parser.error("--expect-sha256 is required for apply and rollback")
    if args.expect_sha256 and not re.fullmatch(r"[0-9a-fA-F]{64}", args.expect_sha256):
        parser.error("--expect-sha256 must be 64 hexadecimal digits")
    path = args.source.expanduser().absolute()
    try:
        source = _read_source(path)
        digest = hashlib.sha256(source).hexdigest()
        if args.expect_sha256 and args.expect_sha256.lower() != digest:
            raise PatchError("Bridge source SHA-256 does not match the expected preimage")
        state, alternate = preview(source)
        next_state = "patched" if state == "unpatched" else "unpatched"
        next_digest = hashlib.sha256(alternate).hexdigest()
        if args.action == "check":
            print(f"{state} sha256={digest} {next_state}_sha256={next_digest}")
        elif (args.action == "apply" and state == "unpatched") or (args.action == "rollback" and state == "patched"):
            _replace_source(path, source, alternate)
            print(f"{next_state} sha256={next_digest}")
        else:
            print(f"{state} sha256={digest} (unchanged)")
    except (OSError, PatchError) as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
