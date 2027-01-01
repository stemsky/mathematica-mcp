"""Offline addon wire diagnostics and absolute-deadline probe regressions."""

from __future__ import annotations

import asyncio
import json
import logging
import threading
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import pytest

from mathematica_mcp import connection, server, session

HOST = "private-host.example.test"
TOKEN = "private-auth-token"
PATH = "/private/notebook.nb"
IDENTIFIER = "private-id"
PAYLOAD = "private-payload"
UNKNOWN_COMMAND = "private-command-name"
PRIVATE_VALUES = (HOST, TOKEN, PATH, IDENTIFIER, PAYLOAD, UNKNOWN_COMMAND)
PONG = b'{"status":"success","result":{"pong":true,"protocol_version":4}}\n'


class _AsyncPeer:
    def __init__(self, monkeypatch, chunks=(), stall=None):
        self.chunks = iter(chunks)
        self.stall = stall
        self.created = 0
        self.closed = 0
        self.requests = []
        self.connect_started = asyncio.Event()
        self.recv_started = asyncio.Event()
        self.unblock = asyncio.Event()
        loop = asyncio.get_running_loop()
        monkeypatch.setattr(connection, "_new_socket", self.open)
        monkeypatch.setattr(loop, "sock_connect", self.connect)
        monkeypatch.setattr(loop, "sock_sendall", self.sendall)
        monkeypatch.setattr(loop, "sock_recv", self.recv)
        monkeypatch.setattr(loop, "getaddrinfo", self.resolve)

    def open(self):
        self.created += 1
        return self

    def close(self):
        self.closed += 1

    def setblocking(self, value):
        assert value is False

    async def resolve(self, host, port, **kwargs):
        assert host == HOST
        return [(None, None, None, None, ("127.0.0.1", port))]

    async def connect(self, sock, address):
        assert sock is self and address[0] == "127.0.0.1"
        self.connect_started.set()
        if self.stall == "connect":
            await self.unblock.wait()

    async def sendall(self, sock, data):
        assert sock is self
        if self.stall == "send":
            await self.unblock.wait()
        self.requests.append(data)

    async def recv(self, sock, size):
        assert sock is self and size == 4096
        self.recv_started.set()
        chunk = next(self.chunks, None)
        if chunk is None:
            await self.unblock.wait()
            return b""
        if isinstance(chunk, OSError):
            raise chunk
        return chunk


@pytest.fixture
def conn(monkeypatch):
    monkeypatch.delenv("MATHEMATICA_WIRE_DIAGNOSTICS", raising=False)
    # Configure an already-owned stream; the probe must leave it untouched.
    wire = connection.MathematicaConnection(host=HOST, port=12345, _auth_token=TOKEN)
    wire._socket = Mock(spec_set=[])  # no shared socket operations are allowed
    wire._recv_buffer.extend(IDENTIFIER.encode())
    wire._last_error = PATH
    wire._next_retry_at = float("inf")
    monkeypatch.setattr(connection, "_global_connection", wire)
    return wire


def _assert_stream_unchanged(conn, socket):
    assert conn._socket is socket
    assert conn._recv_buffer == IDENTIFIER.encode()
    assert conn.last_error == PATH and conn._next_retry_at == float("inf")
    assert not socket.mock_calls


def _assert_safe(text):
    assert not any(value in text for value in PRIVATE_VALUES)
    assert "127.0.0.1" not in text and "12345" not in text


async def test_probe_timeout_while_queued_never_connects_or_writes(conn, monkeypatch):
    peer = _AsyncPeer(monkeypatch)
    socket = conn._socket
    monkeypatch.setattr(connection, "PROBE_TIMEOUT", 0.1)
    with conn._lock:
        result = await conn.probe_ping()
        assert result["stage"] == "waiting_for_lock" and result["error"] == "timeout"
        assert 0 < result["elapsed_ms"] < 1000 and result["received_bytes"] == 0
    await asyncio.sleep(0)
    assert peer.created == peer.closed == 0 and peer.requests == []
    _assert_stream_unchanged(conn, socket)


@pytest.mark.parametrize("phase", ["queued", "connecting", "reading"])
async def test_cancelled_probe_never_leaves_work_behind(conn, monkeypatch, phase):
    peer = _AsyncPeer(monkeypatch, stall="connect" if phase == "connecting" else None)
    socket = conn._socket
    queued = asyncio.Event()
    original_gate = conn._lock

    class Gate:
        def acquire(self, blocking):
            queued.set()
            return original_gate.acquire(blocking=blocking)

        def release(self):
            original_gate.release()

    if phase == "queued":
        conn._lock = Gate()
        original_gate.acquire()
    task = asyncio.create_task(conn.probe_ping())
    try:
        reached = {"queued": queued, "connecting": peer.connect_started, "reading": peer.recv_started}[phase]
        await asyncio.wait_for(reached.wait(), timeout=1)
    finally:
        task.cancel()
        try:
            with pytest.raises(asyncio.CancelledError):
                await task
        finally:
            if phase == "queued":
                assert original_gate.locked()  # still held by the other request
                original_gate.release()
    peer.unblock.set()
    await asyncio.sleep(0)
    assert not original_gate.locked()
    assert peer.created == peer.closed == int(phase != "queued")
    assert len(peer.requests) == int(phase == "reading")
    _assert_stream_unchanged(conn, socket)


@pytest.mark.parametrize(
    ("stall", "chunks", "stage", "count"),
    [
        ("connect", (), "connecting", 0),
        ("send", (), "sending", 0),
        (None, (), "waiting_for_first_byte", 0),
        (None, (b'{"res', b'ult": '), "waiting_for_lf", 11),
    ],
)
async def test_probe_classifies_stalled_io(conn, monkeypatch, stall, chunks, stage, count):
    peer = _AsyncPeer(monkeypatch, chunks, stall)
    socket = conn._socket
    monkeypatch.setattr(connection, "PROBE_TIMEOUT", 0.1)
    result = await conn.probe_ping()
    assert result == {
        "success": False,
        "stage": stage,
        "elapsed_ms": result["elapsed_ms"],
        "received_bytes": count,
        "error": "timeout",
    }
    assert 0 < result["elapsed_ms"] < 1000
    assert peer.created == peer.closed == 1
    assert len(peer.requests) == int(stall is None)
    _assert_stream_unchanged(conn, socket)


async def test_deadline_expiring_between_connect_and_send_never_writes(conn, monkeypatch):
    peer = _AsyncPeer(monkeypatch, stall="connect")
    # Advance the probe clock, not the loop's clock, so the explicit pre-send
    # deadline check (not cancellation by wait_for's timer) stops the write.
    now = 100.0
    monkeypatch.setattr(connection, "time", SimpleNamespace(monotonic=lambda: now))
    task = asyncio.create_task(conn.probe_ping())
    await asyncio.wait_for(peer.connect_started.wait(), timeout=1)
    now += connection.PROBE_TIMEOUT + 1
    peer.unblock.set()
    result = await task
    assert result["error"] == "timeout" and result["stage"] == "sending"
    assert peer.requests == [] and peer.created == peer.closed == 1


async def test_partial_chunk_does_not_restart_deadline_after_queueing(conn, monkeypatch):
    peer = _AsyncPeer(monkeypatch, (b'{"res', b'ult"'))
    now = 100.0
    monkeypatch.setattr(connection, "time", SimpleNamespace(monotonic=lambda: now))
    queued = asyncio.Event()
    original_gate = conn._lock

    class Gate:
        def acquire(self, blocking):
            queued.set()
            return original_gate.acquire(blocking=blocking)

        def release(self):
            original_gate.release()

    async def recv(sock, size):
        nonlocal now
        now += 0.8
        return await peer.recv(sock, size)

    conn._lock = Gate()
    monkeypatch.setattr(asyncio.get_running_loop(), "sock_recv", recv)
    with original_gate:
        task = asyncio.create_task(conn.probe_ping())
        await asyncio.wait_for(queued.wait(), timeout=1)
        now += 1.5
    result = await task
    assert result == {
        "success": False,
        "error": "timeout",
        "stage": "waiting_for_lf",
        "elapsed_ms": 3100.0,
        "received_bytes": 9,
    }
    assert peer.created == peer.closed == 1 and len(peer.requests) == 1


async def test_status_probe_uses_only_direct_ping_and_safe_result(conn, monkeypatch, caplog):
    peer_reply = (
        json.dumps(
            {
                "status": "success",
                "id": IDENTIFIER,
                "result": {
                    "pong": True,
                    "protocol_version": 4,
                    "timestamp": PAYLOAD,
                    "path": PATH,
                },
            }
        ).encode()
        + b"\n"
    )
    peer = _AsyncPeer(monkeypatch, (peer_reply[:8], peer_reply[8:]))
    forbidden = AsyncMock(side_effect=AssertionError("unexpected normal status, features, or fallback"))
    for name in (
        "get_mathematica_status",
        "_addon_result",
        "get_feature_status",
        "get_kernel_session",
        "execute_in_kernel",
    ):
        monkeypatch.setattr(server, name, forbidden)
    monkeypatch.setattr(session, "get_kernel_session", forbidden)
    monkeypatch.setattr(session, "prewarm_kernel", forbidden)
    with caplog.at_level(logging.INFO, logger=connection.logger.name):
        text = await server.status(probe=True)
    forbidden.assert_not_called()
    result = json.loads(text)
    assert result == {
        "success": True,
        "connection_mode": "addon",
        "pong": True,
        "protocol_version": 4,
        "stage": "complete",
        "elapsed_ms": result["elapsed_ms"],
        "received_bytes": len(peer_reply),
    }
    assert peer.requests[0].endswith(b"\n")
    assert [json.loads(message) for message in peer.requests] == [{"command": "ping", "params": {}, "token": TOKEN}]
    assert peer.created == peer.closed == 1
    assert "addon_wire" not in caplog.text  # successful probe result needs no log opt-in
    _assert_safe(text)


@pytest.mark.parametrize(
    ("chunks", "stage", "error"),
    [
        ((OSError(f"{HOST} {TOKEN} {PATH} {IDENTIFIER}"),), "waiting_for_first_byte", "transport_error"),
        ((b"",), "waiting_for_first_byte", "transport_error"),
        ((b"x" * 4096, b"x" * 4096, b"x"), "waiting_for_lf", "response_too_large"),
        ((PAYLOAD.encode() + b"\n",), "complete", "invalid_response"),
        ((json.dumps({"status": "error", "message": PATH}).encode() + b"\n",), "complete", "addon_error"),
        ((b'{"result":{"pong":false}}\n',), "complete", "invalid_pong"),
    ],
)
async def test_probe_failure_is_bounded_and_never_copies_peer_data(conn, monkeypatch, caplog, chunks, stage, error):
    peer = _AsyncPeer(monkeypatch, chunks)
    conn._wire_diagnostics = True
    with caplog.at_level(logging.INFO, logger=connection.logger.name):
        result = await conn.probe_ping()
    assert not result["success"] and result["stage"] == stage and result["error"] == error
    assert peer.created == peer.closed == 1
    assert f"command=ping stage={stage}" in caplog.text and f"error={error}" in caplog.text
    _assert_safe(json.dumps(result) + caplog.text)


@pytest.mark.parametrize("extra", [{}, {"protocol_version": PAYLOAD}, {"protocol_version": True}])
async def test_probe_can_identify_pong_without_a_valid_protocol_version(conn, monkeypatch, extra):
    frame = json.dumps({"status": "ok", "result": {"pong": True, **extra}}).encode() + b"\n"
    _AsyncPeer(monkeypatch, (frame,))
    result = await conn.probe_ping()
    assert result["pong"] is True and result["protocol_version"] is None
    _assert_safe(json.dumps(result))


async def test_status_probe_failure_does_not_attempt_kernel_fallback(conn, monkeypatch):
    _AsyncPeer(monkeypatch, (ConnectionResetError(PAYLOAD),))
    forbidden = AsyncMock(side_effect=AssertionError("probe must not fall back"))
    monkeypatch.setattr(server, "get_mathematica_status", forbidden)
    monkeypatch.setattr(server, "get_kernel_session", forbidden)
    text = await server.status(probe=True)
    forbidden.assert_not_called()
    assert json.loads(text)["error"] == "transport_error"
    _assert_safe(text)


@pytest.mark.parametrize("enabled", [False, True])
def test_normal_trace_is_opt_in_and_uses_only_allowlisted_commands(monkeypatch, caplog, enabled):
    if enabled:
        monkeypatch.setenv("MATHEMATICA_WIRE_DIAGNOSTICS", "1")
    else:
        monkeypatch.delenv("MATHEMATICA_WIRE_DIAGNOSTICS", raising=False)
    wire = connection.MathematicaConnection(host=HOST, port=12345, _auth_token=TOKEN)
    failure = ConnectionResetError(" ".join(PRIVATE_VALUES))
    fake = Mock()
    fake.recv.side_effect = (PONG[:8], PONG[8:], PAYLOAD.encode(), failure)
    wire._socket = fake
    with caplog.at_level(logging.INFO, logger=connection.logger.name):
        assert wire.send_command("get_status")["pong"] is True
        with pytest.raises(ConnectionError):
            wire.send_command(UNKNOWN_COMMAND, {"path": PATH, "notebook_id": IDENTIFIER})
    stages = [record.getMessage().split("stage=", 1)[1].split()[0] for record in caplog.records]
    if enabled:
        assert stages == [
            "waiting_for_lock",
            "before_send",
            "sending",
            "waiting_for_first_byte",
            "waiting_for_lf",
            "complete",
            "waiting_for_lock",
            "before_send",
            "sending",
            "waiting_for_first_byte",
            "waiting_for_lf",
            "waiting_for_lf",
        ]
        assert "command=get_status stage=complete" in caplog.text
        assert "command=other stage=waiting_for_lf" in caplog.text and "error=transport_error" in caplog.text
    else:
        assert stages == []
    _assert_safe(caplog.text)


def test_ordinary_connect_failure_logs_no_address_or_exception(monkeypatch, caplog):
    monkeypatch.setenv("MATHEMATICA_WIRE_DIAGNOSTICS", "1")
    fake = Mock()
    fake.connect.side_effect = OSError(" ".join(PRIVATE_VALUES))
    monkeypatch.setattr(connection, "_new_socket", lambda: fake)
    wire = connection.MathematicaConnection(host=HOST, port=12345, _auth_token=TOKEN)
    with caplog.at_level(logging.INFO, logger=connection.logger.name), pytest.raises(ConnectionError):
        wire.send_command("get_status")
    assert "command=get_status stage=connecting" in caplog.text and "error=transport_error" in caplog.text
    _assert_safe(caplog.text)
    fake.close.assert_called_once_with()
    fake.sendall.assert_not_called()


def test_ordinary_connect_does_not_publish_unconnected_socket(monkeypatch):
    wire = connection.MathematicaConnection()
    started = threading.Event()
    release = threading.Event()
    result = []
    fake = Mock()

    def connect(address):
        started.set()
        assert release.wait(timeout=2)

    fake.connect.side_effect = connect
    monkeypatch.setattr(connection, "_new_socket", lambda: fake)
    worker = threading.Thread(target=lambda: result.append(wire.connect()))
    worker.start()
    try:
        assert started.wait(timeout=2)
        assert not wire.is_connected() and wire._socket is None and wire._lock.locked()
        wire.disconnect()  # Must not block behind connect or resurrect this socket.
    finally:
        release.set()
        worker.join(timeout=3)
    assert not worker.is_alive() and result == [False]
    assert not wire.is_connected()
    fake.close.assert_called_once_with()
