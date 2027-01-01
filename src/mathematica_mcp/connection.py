import asyncio
import contextlib
import json
import logging
import os
import socket
import threading
import time
from contextvars import ContextVar
from dataclasses import dataclass, field
from typing import Any

from .cache import MUTATING_COMMANDS, bump_notebook_epoch

logger = logging.getLogger("mathematica_mcp.connection")

DEFAULT_HOST = "localhost"
DEFAULT_PORT = 9881

# Bump in lockstep with $MCPProtocolVersion in addon/MathematicaMCP.wl. Users'
# addons live in $UserBaseDirectory/Kernel/init.m and do NOT update with pip, so
# the client detects skew and tells them to reinstall (plan §3.8).
ADDON_PROTOCOL_VERSION = 4
SOCKET_TIMEOUT = 180.0
MAX_RESPONSE_BYTES = 20 * 1024 * 1024
MAX_REQUEST_BYTES = 5 * 1024 * 1024
PROBE_TIMEOUT = 3.0
_PROBE_RESPONSE_BYTES = 8192
_PROBE_LOCK_INTERVAL = 0.05
_SAFE_WIRE_COMMANDS = frozenset({"ping", "get_status", "get_notebooks", "batch_commands"})


@dataclass
class _WireTrace:
    command: str
    enabled: bool
    started: float = field(default_factory=lambda: time.monotonic())
    stage: str = field(default="waiting_for_lock", init=False)
    received_bytes: int = field(default=0, init=False)

    def __post_init__(self):
        if self.command not in _SAFE_WIRE_COMMANDS:
            self.command = "other"
        self.record(self.stage)

    def elapsed_ms(self) -> float:
        return round((time.monotonic() - self.started) * 1000, 2)

    def record(self, stage: str) -> None:
        self.stage = stage
        if self.enabled:
            logger.info(
                "addon_wire command=%s stage=%s elapsed_ms=%.2f received_bytes=%d",
                self.command,
                self.stage,
                self.elapsed_ms(),
                self.received_bytes,
            )

    def log_error(self, code: str) -> None:
        if self.enabled:
            logger.info(
                "addon_wire command=%s stage=%s elapsed_ms=%.2f received_bytes=%d error=%s",
                self.command,
                self.stage,
                self.elapsed_ms(),
                self.received_bytes,
                code,
            )

    def probe_result(self, *, error: str | None = None, protocol_version: int | None = None) -> dict[str, Any]:
        result = {"stage": self.stage, "elapsed_ms": self.elapsed_ms(), "received_bytes": self.received_bytes}
        if error is not None:
            self.log_error(error)
            return {"success": False, **result, "error": error}
        return {
            "success": True,
            **result,
            "connection_mode": "addon",
            "pong": True,
            "protocol_version": protocol_version,
        }


class _ResponseTooLarge(ValueError):
    pass


class _AddonCancelled(Exception):
    """A worker observed its caller cancelling before send was committed."""


class _AddonCancellation:
    """One cancellation/dispatch decision shared by an async caller and its worker."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._cancelled = False
        self._committed = False

    def cancel(self) -> None:
        with self._lock:
            if not self._committed:
                self._cancelled = True

    def checkpoint(self, *, commit_send: bool = False) -> None:
        with self._lock:
            if self._cancelled:
                raise _AddonCancelled("Addon command cancelled before dispatch")
            if commit_send:
                self._committed = True


_addon_cancellation: ContextVar[_AddonCancellation | None] = ContextVar("addon_cancellation", default=None)


def _take_frame(buffer: bytearray, limit: int, trace: _WireTrace | None) -> bytes | None:
    if trace is not None:
        trace.received_bytes = len(buffer)
    if len(buffer) > limit:
        raise _ResponseTooLarge("Response too large")
    idx = buffer.find(b"\n")
    if idx == -1:
        if trace is not None and buffer and trace.stage != "waiting_for_lf":
            trace.record("waiting_for_lf")
        return None
    line = bytes(buffer[:idx])
    del buffer[: idx + 1]  # preserve the remainder on persistent connections
    if trace is not None:
        trace.record("complete")
    return line


def _new_socket() -> socket.socket:
    return socket.socket(socket.AF_INET, socket.SOCK_STREAM)


def _remaining(deadline: float) -> float:
    remaining = deadline - time.monotonic()
    if remaining <= 0:
        raise TimeoutError
    return remaining


def _addon_unavailable(last_error: str) -> ConnectionError:
    error_detail = f" Last error: {last_error}." if last_error else ""
    return ConnectionError(
        "Could not connect to Mathematica addon. "
        "Ensure Mathematica is running and execute: StartMCPServer[]."
        f"{error_detail}"
    )


@dataclass
class MathematicaConnection:
    host: str = field(default_factory=lambda: os.getenv("MATHEMATICA_HOST", DEFAULT_HOST))
    port: int = field(default_factory=lambda: int(os.getenv("MATHEMATICA_PORT", DEFAULT_PORT)))
    _socket: socket.socket | None = field(default=None, repr=False)
    _lock: threading.Lock = field(default_factory=threading.Lock, repr=False)
    _socket_state: threading.Lock = field(default_factory=threading.Lock, repr=False, init=False)
    _disconnect_epoch: int = field(default=0, repr=False, init=False)
    _auth_token: str = field(default_factory=lambda: os.getenv("MATHEMATICA_MCP_TOKEN", ""))
    _wire_diagnostics: bool = field(
        default_factory=lambda: os.getenv("MATHEMATICA_WIRE_DIAGNOSTICS") == "1", repr=False, init=False
    )
    retry_backoff_seconds: float = field(default_factory=lambda: float(os.getenv("MATHEMATICA_RETRY_BACKOFF", "2.0")))
    _next_retry_at: float = field(default=0.0, repr=False)
    _last_error: str = field(default="", repr=False)
    _recv_buffer: bytearray = field(default_factory=bytearray, repr=False)
    _lock_acquisitions: int = field(default=0, repr=False)
    _lock_wait_times: list = field(default_factory=list, repr=False)
    _lock_hold_times: list = field(default_factory=list, repr=False)

    _MAX_METRIC_SAMPLES: int = field(default=200, repr=False)

    def connect(self) -> bool:
        with self._lock:
            return self._connect_locked()

    def _connect_locked(self, *, cancellation: _AddonCancellation | None = None) -> bool:
        # The wire lock serializes ordinary connect/send and the probe. A separate
        # state lock lets shutdown interrupt an active recv without waiting for it.
        with self._socket_state:
            if self._socket is not None:
                return True
            if not self.can_retry():
                return False
            epoch = self._disconnect_epoch
        candidate = None
        try:
            candidate = _new_socket()
            # Windows can spend two seconds on each refused loopback connect.
            # This is only the connection attempt, not a limit on evaluation.
            candidate.settimeout(0.5 if self.host in {"localhost", "127.0.0.1"} else SOCKET_TIMEOUT)
            if cancellation is not None:
                cancellation.checkpoint()
            candidate.connect((self.host, self.port))
            candidate.settimeout(SOCKET_TIMEOUT)
            if cancellation is not None:
                cancellation.checkpoint()
            with self._socket_state:
                if epoch != self._disconnect_epoch:
                    return False  # shutdown occurred during connect
                self._last_error = ""
                self._next_retry_at = 0.0
                self._recv_buffer = bytearray()
                self._socket, candidate = candidate, None
            logger.info("Connected to Mathematica addon")
            return True
        except _AddonCancelled:
            raise  # close the unpublished candidate without arming retry backoff
        except Exception as e:
            logger.error("Failed to connect to Mathematica addon")
            self._last_error = str(e)
            self._next_retry_at = time.monotonic() + self.retry_backoff_seconds
            return False
        finally:
            if candidate is not None:
                with contextlib.suppress(OSError):
                    candidate.close()

    def disconnect(self):
        with self._socket_state:
            self._disconnect_epoch += 1
            if self._socket is not None:
                # Wake any worker blocked in recv without stopping the GUI kernel.
                with contextlib.suppress(OSError, AttributeError):
                    self._socket.shutdown(socket.SHUT_RDWR)
            self._clear_socket_locked()
        logger.info("Disconnected from Mathematica")

    def _close_socket_on_error(self) -> None:
        with self._socket_state:
            self._clear_socket_locked()

    def _clear_socket_locked(self) -> None:
        if self._socket is not None:
            with contextlib.suppress(Exception):
                self._socket.close()
        self._socket = None
        self._recv_buffer = bytearray()

    def can_retry(self) -> bool:
        return time.monotonic() >= self._next_retry_at

    @property
    def last_error(self) -> str:
        return self._last_error

    def is_connected(self) -> bool:
        # Only actually connected sockets are published; this is not a ping.
        return self._socket is not None

    def _request_bytes(self, command: str, params: dict[str, Any] | None = None) -> bytes:
        request = {"command": command, "params": params or {}}
        if self._auth_token:
            request["token"] = self._auth_token
        return (json.dumps(request) + "\n").encode("utf-8")

    def send_command(
        self,
        command: str,
        params: dict[str, Any] | None = None,
        timeout: float | None = None,
    ) -> dict[str, Any]:
        cancellation = _addon_cancellation.get()
        if cancellation is not None:
            cancellation.checkpoint()  # cancellation while queued in the executor
        lock_wait_start = time.monotonic()
        trace = _WireTrace(command, True, lock_wait_start) if self._wire_diagnostics else None
        with self._lock:
            lock_acquired_at = time.monotonic()
            wait_ms = (lock_acquired_at - lock_wait_start) * 1000
            self._lock_acquisitions += 1
            self._lock_wait_times.append(wait_ms)
            if len(self._lock_wait_times) > self._MAX_METRIC_SAMPLES:
                del self._lock_wait_times[: len(self._lock_wait_times) - self._MAX_METRIC_SAMPLES]
            sock = None
            try:
                if cancellation is not None:
                    cancellation.checkpoint()  # cancellation while waiting for the wire lock
                if self._socket is None:
                    if trace is not None:
                        trace.record("connecting")
                    if not self._connect_locked(cancellation=cancellation):
                        raise _addon_unavailable(self.last_error)
                sock = self._socket
                if sock is None:
                    raise ConnectionError("Connection closed before sending data")
                if trace is not None:
                    trace.record("before_send")
                request_bytes = self._request_bytes(command, params)
                if len(request_bytes) > MAX_REQUEST_BYTES:
                    # Pre-I/O validation — socket is still healthy, don't
                    # close it.  Raise directly so the caller can retry
                    # with a smaller payload.
                    raise ValueError("Request too large")

                # Apply per-command timeout if specified, otherwise keep default
                effective_timeout = timeout if timeout is not None else SOCKET_TIMEOUT
                sock.settimeout(effective_timeout)
                if trace is not None:
                    trace.record("sending")
                if cancellation is not None:
                    # This is the send commitment point. Never hold the token lock
                    # during socket I/O or attempt to undo Wolfram work past it.
                    cancellation.checkpoint(commit_send=True)
                sock.sendall(request_bytes)
                if trace is not None:
                    trace.record("waiting_for_first_byte")

                # --- I/O boundary: errors below mean the connection is
                # in an unknown state and must be torn down. ---
                response_bytes = self._receive_framed_json(trace=trace)
                response = json.loads(response_bytes.decode("utf-8"))

                if response.get("status") == "error":
                    if trace is not None:
                        trace.log_error("addon_error")
                    error_msg = response.get("message", "Unknown error from Mathematica")
                    raise RuntimeError(f"Mathematica error: {error_msg}")

                result = response.get("result", {})
                # Surface the addon's per-response state delta (plan §3.6) into
                # the result dict so callers can pass it through.
                if isinstance(result, dict) and "state_delta" in response:
                    result.setdefault("state_delta", response["state_delta"])
                # Single chokepoint for notebook-mutation tracking: a successful
                # notebook-mutating command invalidates any cached screenshots.
                # Errors raise above and never reach here.
                if command in MUTATING_COMMANDS:
                    bump_notebook_epoch()
                return result

            except _AddonCancelled:
                if trace is not None:
                    trace.log_error("cancelled")
                raise
            except TimeoutError:
                if trace is not None:
                    trace.log_error("timeout")
                self._last_error = "Timeout waiting for Mathematica response"
                self._next_retry_at = time.monotonic() + self.retry_backoff_seconds
                self._close_socket_on_error()
                raise TimeoutError(
                    "Timeout waiting for Mathematica response. The computation may be too slow."
                ) from None
            except OSError as e:
                if trace is not None:
                    trace.log_error("transport_error")
                if sock is None:
                    raise  # connect already handled cleanup and retry state
                self._last_error = str(e)
                self._next_retry_at = time.monotonic() + self.retry_backoff_seconds
                self._close_socket_on_error()
                raise ConnectionError(f"Connection to Mathematica lost: {e}") from e
            except (json.JSONDecodeError, UnicodeDecodeError) as e:
                # Corrupted response — connection is poisoned.
                if trace is not None:
                    trace.log_error("invalid_response")
                self._last_error = f"Invalid JSON response: {e}"
                self._close_socket_on_error()
                raise ValueError(f"Invalid JSON response from Mathematica: {e}") from e
            except _ResponseTooLarge as e:
                if trace is not None:
                    trace.log_error("response_too_large")
                self._last_error = str(e)
                self._close_socket_on_error()
                raise
            except (TypeError, ValueError):
                # Pre-I/O validation (e.g. request too large) leaves the socket untouched.
                if trace is not None:
                    trace.log_error("invalid_response" if trace.stage == "complete" else "invalid_request")
                raise
            finally:
                # Restore default socket timeout if we changed it
                if timeout is not None and sock is not None and self._socket is sock:
                    with contextlib.suppress(OSError):
                        sock.settimeout(SOCKET_TIMEOUT)
                hold_ms = (time.monotonic() - lock_acquired_at) * 1000
                self._lock_hold_times.append(hold_ms)
                if len(self._lock_hold_times) > self._MAX_METRIC_SAMPLES:
                    del self._lock_hold_times[: len(self._lock_hold_times) - self._MAX_METRIC_SAMPLES]

    def get_lock_metrics(self) -> dict[str, Any]:
        """Return lock contention metrics for diagnostic reporting."""
        from .telemetry import _percentile

        return {
            "acquisitions": self._lock_acquisitions,
            "wait_p50_ms": round(_percentile(self._lock_wait_times, 50), 2),
            "wait_p95_ms": round(_percentile(self._lock_wait_times, 95), 2),
            "hold_p50_ms": round(_percentile(self._lock_hold_times, 50), 2),
            "hold_p95_ms": round(_percentile(self._lock_hold_times, 95), 2),
        }

    def _receive_framed_json(self, buffer_size: int = 65536, *, trace: _WireTrace | None = None) -> bytes:
        """Read one newline-delimited JSON frame.

        Uses a persistent _recv_buffer so leftover bytes from a previous
        recv are available for the next frame.
        """
        sock, buffer = self._socket, self._recv_buffer
        if sock is None:
            raise ConnectionError("Connection closed before receiving data")
        while True:
            line = _take_frame(buffer, MAX_RESPONSE_BYTES, trace)
            if line is not None:
                return line
            chunk = sock.recv(buffer_size)
            if not chunk:
                raise ConnectionError("Connection closed before receiving data")
            buffer.extend(chunk)

    async def probe_ping(self) -> dict[str, Any]:
        """Bounded direct addon ping. Do not touch the persistent socket or its backoff."""
        trace = _WireTrace("ping", self._wire_diagnostics)
        deadline = trace.started + PROBE_TIMEOUT
        try:
            remaining = _remaining(deadline)
            frame = await asyncio.wait_for(self._probe_frame(trace, deadline), timeout=remaining)
            response = json.loads(frame.decode("utf-8"))
            _remaining(deadline)
        except asyncio.CancelledError:
            trace.log_error("cancelled")
            raise
        except (asyncio.TimeoutError, TimeoutError):
            return trace.probe_result(error="timeout")
        except _ResponseTooLarge:
            return trace.probe_result(error="response_too_large")
        except (ValueError, OverflowError, RecursionError):
            return trace.probe_result(
                error="invalid_response" if trace.stage == "complete" else "invalid_configuration"
            )
        except OSError:
            return trace.probe_result(error="transport_error")

        if isinstance(response, dict):
            if response.get("status") == "error":
                return trace.probe_result(error="addon_error")
            result = response.get("result")
            if isinstance(result, dict) and result.get("pong") is True:
                version = result.get("protocol_version")
                protocol_version = version if type(version) is int and 0 <= version <= 65535 else None
                return trace.probe_result(protocol_version=protocol_version)
        return trace.probe_result(error="invalid_pong")

    async def _probe_frame(self, trace: _WireTrace, deadline: float) -> bytes:
        # The shared gate is a threading lock used by normal blocking commands.
        # Don't queue a blocking send worker that could run after cancellation
        # or a missed deadline. Only optional hostname resolution uses a worker.
        while True:
            remaining = _remaining(deadline)
            if self._lock.acquire(blocking=False):
                break
            await asyncio.sleep(min(_PROBE_LOCK_INTERVAL, remaining))
        try:
            _remaining(deadline)
            trace.record("before_send")
            request = self._request_bytes("ping")
            if len(request) > MAX_REQUEST_BYTES:
                raise ValueError("Request too large")
            trace.record("connecting")
            loop = asyncio.get_running_loop()
            # Windows' Proactor loop requires a numeric address for sock_connect.
            host = "127.0.0.1" if self.host.lower() == DEFAULT_HOST else self.host
            try:
                socket.inet_pton(socket.AF_INET, host)
                address = (host, self.port)
            except OSError:
                infos = await loop.getaddrinfo(host, self.port, family=socket.AF_INET, type=socket.SOCK_STREAM)
                address = infos[0][4]
            _remaining(deadline)
            with contextlib.closing(_new_socket()) as sock:
                sock.setblocking(False)
                _remaining(deadline)
                await loop.sock_connect(sock, address)
                trace.record("sending")
                _remaining(deadline)
                await loop.sock_sendall(sock, request)
                trace.record("waiting_for_first_byte")
                buffer = bytearray()
                while True:
                    _remaining(deadline)
                    chunk = await loop.sock_recv(sock, 4096)
                    if not chunk:
                        raise ConnectionError("Connection closed before receiving a complete frame")
                    buffer.extend(chunk)
                    frame = _take_frame(buffer, _PROBE_RESPONSE_BYTES, trace)
                    if frame is not None:
                        return frame
        finally:
            self._lock.release()


_global_connection: MathematicaConnection | None = None
_global_lock = threading.Lock()


def get_addon_connection() -> MathematicaConnection:
    """Get the shared wire gate without connecting or waiting for its owner."""
    global _global_connection
    with _global_lock:
        if _global_connection is None:
            _global_connection = MathematicaConnection()
        return _global_connection


def get_mathematica_connection() -> MathematicaConnection:
    conn = get_addon_connection()
    if not conn.is_connected() and not conn.connect():
        raise _addon_unavailable(conn.last_error)
    return conn


def close_connection():
    global _global_connection
    with _global_lock:
        conn, _global_connection = _global_connection, None
    if conn is not None:
        conn.disconnect()
