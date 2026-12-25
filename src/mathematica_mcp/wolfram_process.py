"""Own cold WolframScript children so stdio shutdown can interrupt blocking calls."""

from __future__ import annotations

import contextlib
import os
import signal
import subprocess
import threading
from pathlib import Path

stopping = threading.Event()
_lock = threading.Lock()
_running: set[subprocess.Popen] = set()


def _kill_tree(proc: subprocess.Popen) -> None:
    if proc.poll() is not None:
        return
    # WolframScript launches a separate kernel. Only target our own live child
    # and its descendants, never a user-owned notebook or another MCP session.
    if os.name == "nt":
        taskkill = Path(os.environ["SYSTEMROOT"]) / "System32" / "taskkill.exe"
        with contextlib.suppress(OSError, subprocess.TimeoutExpired):
            subprocess.run(
                [str(taskkill), "/pid", str(proc.pid), "/t", "/f"],
                capture_output=True,
                timeout=1,
                creationflags=subprocess.CREATE_NO_WINDOW,
            )
    else:
        with contextlib.suppress(ProcessLookupError):
            os.killpg(proc.pid, signal.SIGKILL)
    with contextlib.suppress(OSError):
        proc.kill()


def shutdown() -> None:
    """Stop new spawns (including warm-to-cold retries) and interrupt existing ones."""
    with _lock:
        stopping.set()
        children = tuple(_running)
    for proc in children:
        _kill_tree(proc)


def _decode(data: bytes) -> str:
    try:
        return data.decode("utf-8")
    except UnicodeDecodeError:
        # Windows WolframScript can write in the local code page even when
        # the Python interpreter and the MCP wire both use UTF-8.
        return data.decode("mbcs" if os.name == "nt" else "utf-8", errors="replace")


def ascii_wl(code: str) -> str:
    """Encode WL source for Windows WolframScript, not JSON or Python escapes."""
    if code.isascii():
        return code
    return "".join(
        ch if ch.isascii() else f"\\:{ord(ch):04x}" if ord(ch) <= 0xFFFF else f"\\|{ord(ch):06x}" for ch in code
    )


def run(executable: str, code: str, timeout: int) -> subprocess.CompletedProcess[str]:
    args = [executable, "-code", ascii_wl(code) if os.name == "nt" else code]
    with _lock:
        if stopping.is_set():
            raise RuntimeError("MCP server is shutting down")
        proc = subprocess.Popen(
            args,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            start_new_session=os.name != "nt",
        )
        _running.add(proc)
    try:
        with proc:
            try:
                out, err = proc.communicate(timeout=timeout)
            except BaseException:
                _kill_tree(proc)
                raise
        return subprocess.CompletedProcess(args, proc.returncode, _decode(out), _decode(err))
    finally:
        with _lock:
            _running.discard(proc)
