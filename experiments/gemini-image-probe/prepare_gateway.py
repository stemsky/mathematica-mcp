"""Prepare an isolated Gemini Image Probe OAuth gateway without starting it."""

from __future__ import annotations

import argparse
import json
import os
import re
import secrets
import stat
from contextlib import suppress
from pathlib import Path

WORKSPACE_ROOT = Path(__file__).resolve().parents[3]
DEFAULT_PROBE_PORT = 18765
DEFAULT_LISTEN_PORT = 18766
# Existing proxy, Mathematica, bridge, add-on, and tunnel metrics listeners.
PRODUCTION_PORTS = {7897, 8765, 8766, 9881, 20241}
QUICK_ORIGIN = re.compile(r"https://[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?[.]trycloudflare[.]com")
NAMED_PROBE_ORIGIN = "https://gemini-image-probe.bitconcevol.online"


class PreparationError(ValueError):
    pass


def _validate_origin_and_ports(public_url: str, probe_port: int, listen_port: int) -> None:
    quick_origin = QUICK_ORIGIN.fullmatch(public_url) is not None and public_url not in {
        "https://api.trycloudflare.com",
        "https://www.trycloudflare.com",
    }
    if public_url != NAMED_PROBE_ORIGIN and not quick_origin:
        raise PreparationError(
            f"--public-url must be {NAMED_PROBE_ORIGIN} or an assigned https://<host>.trycloudflare.com origin,"
            " without a path, query, fragment, or explicit port"
        )
    for flag, port in (("--probe-port", probe_port), ("--listen-port", listen_port)):
        if type(port) is not int or not 1 <= port <= 65535 or port in PRODUCTION_PORTS:
            raise PreparationError(f"{flag} must be a valid, non-production TCP port")
    if probe_port == listen_port:
        raise PreparationError("The gateway listener and the probe upstream must use different ports")


def _local_path(path: Path) -> Path:
    expanded = path.expanduser()
    if os.name == "nt" and str(expanded).startswith("\\\\"):
        raise PreparationError("Use local paths, not UNC paths")
    return expanded


def _paths(source_dir: Path, runtime_dir: Path) -> tuple[Path, Path]:
    requested = _local_path(runtime_dir)
    if os.path.lexists(requested):
        raise PreparationError("--runtime-dir must not exist")
    parent = _local_path(requested.parent.resolve(strict=True))
    if not parent.is_dir():
        raise PreparationError("--runtime-dir must have an existing local parent directory")
    runtime = parent / requested.name
    source = _local_path(_local_path(source_dir).resolve(strict=True))
    if not source.is_dir():
        raise PreparationError("--source-dir must be a directory containing the two bridge source files")
    for protected in (WORKSPACE_ROOT, source):
        if runtime.is_relative_to(protected) or protected.is_relative_to(runtime):
            raise PreparationError("--runtime-dir must be outside the workspace and the bridge source tree")
    return source, runtime


def _read_code(source: Path, name: str) -> bytes:
    path = source / name
    info = path.lstat()
    reparse_point = getattr(info, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT
    if not stat.S_ISREG(info.st_mode) or reparse_point or info.st_nlink != 1:
        raise PreparationError(f"{name} must be a regular source file, not a link")
    return path.read_bytes()


def _patched_server(source: bytes, probe_port: int, listen_port: int) -> bytes:
    try:
        text = source.decode("utf-8-sig").replace("\r\n", "\n")
    except UnicodeDecodeError:
        raise PreparationError("Bridge server source must be UTF-8") from None

    state_lines = (
        'CONFIG_PATH = os.path.join(BASE_DIR, "bridge-config.json")',
        'STORE_PATH = os.path.join(BASE_DIR, "oauth-store.json")',
        'LOG_PATH = os.path.join(BASE_DIR, "bridge.log")',
        "STORE = OAuthStore(STORE_PATH, CONFIG_PATH)",
    )
    if any(text.splitlines().count(line) != 1 for line in state_lines):
        raise PreparationError("Bridge state layout changed; review the source before preparing a gateway")

    replacements = (
        (
            "OAuth implementation import",
            "from oauth_store import OAuthStore\n\nBASE_DIR = os.path.dirname(os.path.abspath(__file__))",
            "from importlib.util import module_from_spec, spec_from_file_location\n\n"
            "BASE_DIR = os.path.dirname(os.path.abspath(__file__))\n"
            "# Load only the prepared sibling module, even when launched with python -I.\n"
            "_OAUTH_SPEC = spec_from_file_location(\n"
            '    "_gemini_image_probe_oauth_store", os.path.join(BASE_DIR, "oauth_store.py")\n'
            ")\n"
            "if _OAUTH_SPEC is None or _OAUTH_SPEC.loader is None:\n"
            '    raise ImportError("Missing local probe OAuth implementation")\n'
            "_OAUTH_MODULE = module_from_spec(_OAUTH_SPEC)\n"
            "_OAUTH_SPEC.loader.exec_module(_OAUTH_MODULE)\n"
            "OAuthStore = _OAUTH_MODULE.OAuthStore",
        ),
        (
            "loopback upstream",
            'conn = http.client.HTTPConnection("127.0.0.1", 8765, timeout=600)',
            f'conn = http.client.HTTPConnection("127.0.0.1", {probe_port}, timeout=600)',
        ),
        (
            "Mathematica result-format injection",
            "        # The Google bridge chooses the compatibility format for each request.\n"
            '        fwd_headers[MCP_RESULT_FORMAT_HEADER] = "text-content"\n',
            "",
        ),
        ("approval heading", "Mathematica MCP 本地授权审批", "Gemini Image Probe 本地授权审批"),
        ("approval text", "请求连接你本机的 Mathematica MCP 服务。", "请求连接你本机的 Gemini Image Probe 测试服务。"),
        (
            "approval title",
            'page_html("Mathematica MCP 授权审批", body)',
            'page_html("Gemini Image Probe 授权审批", body)',
        ),
        (
            "local-only OAuth denial",
            '            if form.get("action") == "deny":\n'
            '                ru = form.get("redirect_uri") or ""\n'
            '                sep = "&" if "?" in ru else "?"\n'
            '                loc = ru + sep + urllib.parse.urlencode({"error": "access_denied", "state": form.get("state") or ""})\n'
            "                self._send_redirect(loc)\n"
            "                return",
            '            if form.get("action") == "deny":\n'
            "                self._send_html(200, page_html(\n"
            '                    "Gemini Image Probe 授权已拒绝",\n'
            '                    "<h1>授权已拒绝</h1><p>未授予 Gemini Image Probe 访问权限。你可以关闭此页面。</p>",\n'
            "                ))\n"
            "                return",
        ),
        (
            "loopback listener",
            '    host = cfg.get("listen_host", "127.0.0.1")\n    port = int(cfg.get("listen_port", 8766))',
            '    host, port = cfg.get("listen_host"), cfg.get("listen_port")\n'
            f'    if host != "127.0.0.1" or type(port) is not int or port != {listen_port}:\n'
            '        raise RuntimeError("Probe gateway must use its prepared loopback listener")',
        ),
    )
    for label, expected, adapted in replacements:
        if text.count(expected) != 1:
            raise PreparationError(f"Expected exactly one bridge source anchor: {label}")
        text = text.replace(expected, adapted, 1)

    # The production-only selector is optional for older bridge sources.
    selector_line = '        fwd_headers[MCP_SCREENSHOT_FORMAT_HEADER] = "embedded-resource"'
    selectors = re.findall(
        r"(?mi)^[ \t]*fwd_headers[ \t]*\[[ \t]*"
        r'(?:MCP_SCREENSHOT_FORMAT_HEADER|["\']x-mathematica-mcp-screenshot-format["\'])'
        r"[ \t]*\][ \t]*=.*$",
        text,
    )
    if selectors and selectors != [selector_line]:
        raise PreparationError(
            "Unexpected bridge screenshot format injection; review the source before preparing a gateway"
        )
    if selectors:
        text = text.replace(f"\n{selector_line}\n", "\n", 1)
    return text.encode("utf-8")


def _write_new_runtime(runtime: Path, files: tuple[tuple[str, bytes], ...]) -> None:
    runtime.mkdir(mode=0o700, exist_ok=False)
    created: list[Path] = []
    flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_BINARY", 0)
    try:
        for name, payload in files:
            dest = runtime / name
            fd = os.open(dest, flags, 0o600)
            created.append(dest)
            with os.fdopen(fd, "wb") as output:
                output.write(payload)
    except BaseException:
        for dest in reversed(created):
            with suppress(OSError):
                dest.unlink()
        with suppress(OSError):
            runtime.rmdir()
        raise


def prepare_gateway(
    source_dir: Path,
    runtime_dir: Path,
    public_url: str,
    probe_port: int = DEFAULT_PROBE_PORT,
    listen_port: int = DEFAULT_LISTEN_PORT,
) -> Path:
    """Write a new gateway runtime from trusted source text, without importing it."""
    _validate_origin_and_ports(public_url, probe_port, listen_port)
    source, runtime = _paths(source_dir, runtime_dir)
    server = _patched_server(_read_code(source, "server.py"), probe_port, listen_port)
    oauth = _read_code(source, "oauth_store.py")
    for name, code in (("server.py", server), ("oauth_store.py", oauth)):
        try:
            compile(code, name, "exec")
        except (SyntaxError, ValueError):
            raise PreparationError(f"{name} did not pass Python syntax validation") from None

    password = secrets.token_urlsafe(32)
    config = {
        "public_url": public_url,
        "listen_host": "127.0.0.1",
        "listen_port": listen_port,
        "approval_password": password,
    }
    files = (
        ("oauth_store.py", oauth),
        ("bridge-config.json", (json.dumps(config, indent=2) + "\n").encode("utf-8")),
        ("approval-password.txt", (password + "\n").encode("utf-8")),
        # The entrypoint is written last; no runnable gateway if preparation fails.
        ("server.py", server),
    )
    _write_new_runtime(runtime, files)
    return runtime


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--source-dir", type=Path, required=True, help="trusted bridge source directory")
    parser.add_argument(
        "--runtime-dir",
        type=Path,
        required=True,
        help="new directory under a private, local parent outside the workspace",
    )
    parser.add_argument(
        "--public-url",
        required=True,
        help=f"{NAMED_PROBE_ORIGIN} or an assigned Quick Tunnel HTTPS origin, without /mcp",
    )
    parser.add_argument(
        "--probe-port", type=int, default=DEFAULT_PROBE_PORT, help="verified probe upstream (default: 18765)"
    )
    parser.add_argument(
        "--listen-port", type=int, default=DEFAULT_LISTEN_PORT, help="OAuth gateway listener (default: 18766)"
    )
    args = parser.parse_args(argv)
    try:
        runtime = prepare_gateway(args.source_dir, args.runtime_dir, args.public_url, args.probe_port, args.listen_port)
    except (OSError, PreparationError, RuntimeError) as error:
        parser.error(str(error))
    print(f"Prepared gateway in {runtime}; no processes started.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
