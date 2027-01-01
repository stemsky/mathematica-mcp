"""Regression tests for the ordinary addon shim, with no real connection."""

import asyncio
import json
import threading
from concurrent.futures import ThreadPoolExecutor
from unittest.mock import Mock

import pytest

from mathematica_mcp import connection, server

_TEST_TIMEOUT = 5


class _Pause:
    def __init__(self):
        self.loop = asyncio.get_running_loop()
        self.entered = asyncio.Event()
        self.release = threading.Event()

    def __call__(self):
        self.loop.call_soon_threadsafe(self.entered.set)
        assert self.release.wait(_TEST_TIMEOUT), "test did not release worker"


class _ObservedGate:
    def __init__(self):
        self.lock = threading.Lock()
        self.loop = asyncio.get_running_loop()
        self.waiter_entered = asyncio.Event()
        self.waiter_exited = asyncio.Event()
        self.owner_waited = False

    def __enter__(self):
        if waited := self.lock.locked():
            self.loop.call_soon_threadsafe(self.waiter_entered.set)
        self.lock.acquire()
        self.owner_waited = waited

    def __exit__(self, *_):
        waited = self.owner_waited
        self.lock.release()
        if waited:
            self.loop.call_soon_threadsafe(self.waiter_exited.set)


class _FakeWire:
    def __init__(self, *, on_connect=None, on_send=None, on_recv=None, on_timeout=None, drop_reply=False):
        self.on_connect, self.on_send, self.on_recv, self.on_timeout = on_connect, on_send, on_recv, on_timeout
        self.drop_reply = drop_reply
        self.requests = []
        self.timeouts = []
        self.connects = 0
        self.closed = False

    def connect(self, address):
        assert address == ("127.0.0.1", 9881)
        self.connects += 1
        if self.on_connect:
            self.on_connect()

    def settimeout(self, timeout):
        self.timeouts.append(timeout)
        if self.on_timeout:
            self.on_timeout(timeout)

    def sendall(self, payload):
        assert not self.closed
        request = json.loads(payload)
        if self.on_send:
            self.on_send(request)
        self.requests.append(request["command"])

    def recv(self, _size):
        assert not self.closed
        if self.on_recv:
            pause, self.on_recv = self.on_recv, None
            pause()
        if self.drop_reply:
            return b""
        return (json.dumps({"status": "success", "result": {"command": self.requests[-1]}}) + "\n").encode()

    def shutdown(self, _how):
        pytest.fail("cancelling an ordinary tool must not shut down the shared socket")

    def close(self):
        self.closed = True


def _install_wire(monkeypatch, *sockets):
    wire = connection.MathematicaConnection(host="127.0.0.1", port=9881, _auth_token="", retry_backoff_seconds=0)
    opened = []

    def open_socket():
        sock = sockets[len(opened)]
        opened.append(sock)
        return sock

    monkeypatch.setattr(connection, "_new_socket", open_socket)
    monkeypatch.setattr(connection, "_global_connection", wire)
    return wire, opened


async def _wait(event):
    await asyncio.wait_for(event.wait(), _TEST_TIMEOUT)


async def _cancel(task):
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task


@pytest.mark.parametrize("drop_reply", [False, True], ids=["reuse-healthy", "reconnect-after-real-eof"])
async def test_cancelled_waiter_never_writes_or_reconnects_after_in_flight_cancel(monkeypatch, drop_reply):
    pause = _Pause()
    first_sock = _FakeWire(on_recv=pause, drop_reply=drop_reply)
    replacement = _FakeWire()
    wire, opened = _install_wire(monkeypatch, first_sock, replacement)
    epoch = Mock()
    monkeypatch.setattr(connection, "bump_notebook_epoch", epoch)
    gate = wire._lock = _ObservedGate()

    first = asyncio.create_task(server._addon_result("write_cell"))
    try:
        await _wait(pause.entered)
        assert first_sock.requests == ["write_cell"]
        second = asyncio.create_task(server._addon_result("delete_cell"))
        await _wait(gate.waiter_entered)
        await _cancel(first)
        await _cancel(second)
        assert not first_sock.closed
    finally:
        pause.release.set()

    await _wait(gate.waiter_exited)
    assert opened == [first_sock]
    assert first_sock.requests == ["write_cell"]
    assert first_sock.closed is drop_reply
    assert epoch.call_count == int(not drop_reply)

    assert await server._addon_result("get_status") == {"command": "get_status"}
    assert wire.get_lock_metrics()["acquisitions"] == 3
    if drop_reply:
        assert opened == [first_sock, replacement] and replacement.requests == ["get_status"]
    else:
        assert opened == [first_sock] and first_sock.requests == ["write_cell", "get_status"]
        assert wire.last_error == "" and not first_sock.closed


@pytest.mark.parametrize("committed", [False, True], ids=["before-commit", "after-commit-before-write"])
async def test_cancellation_has_a_single_send_commitment_boundary(monkeypatch, committed):
    pause = _Pause()
    sock = _FakeWire(
        on_timeout=None if committed else lambda timeout: pause() if timeout == 97 else None,
        on_send=(lambda request: pause() if request["command"] == "write_cell" else None) if committed else None,
    )
    wire, opened = _install_wire(monkeypatch, sock)
    task = asyncio.create_task(server._addon_result("write_cell", timeout=97))
    try:
        await _wait(pause.entered)
        assert sock.requests == []  # the fake has not performed the write yet
        await _cancel(task)
    finally:
        pause.release.set()

    assert await server._addon_result("get_status") == {"command": "get_status"}
    assert opened == [sock] and not sock.closed and wire.last_error == ""
    assert sock.requests == (["write_cell"] if committed else []) + ["get_status"]
    assert sock.timeouts[-3:] == [97, connection.SOCKET_TIMEOUT, connection.SOCKET_TIMEOUT]


async def test_cancellation_during_connect_closes_only_the_unpublished_candidate(monkeypatch):
    pause = _Pause()
    candidate, replacement = _FakeWire(on_connect=pause), _FakeWire()
    wire, opened = _install_wire(monkeypatch, candidate, replacement)
    task = asyncio.create_task(server._addon_result("delete_cell"))
    try:
        await _wait(pause.entered)
        await _cancel(task)
    finally:
        pause.release.set()

    assert await server._addon_result("get_status") == {"command": "get_status"}
    assert opened == [candidate, replacement]
    assert candidate.closed and candidate.requests == []
    assert not replacement.closed and replacement.requests == ["get_status"]
    assert wire.last_error == "" and wire._next_retry_at == 0


async def test_cancellation_while_executor_is_queued_never_touches_the_wire(monkeypatch):
    pause = _Pause()
    submitted = asyncio.Event()
    sock = _FakeWire()
    wire, opened = _install_wire(monkeypatch, sock)
    loop = asyncio.get_running_loop()
    run_in_executor = loop.run_in_executor
    with ThreadPoolExecutor(max_workers=1) as pool:
        blocker = run_in_executor(pool, pause)

        def submit(executor, func, *args):
            result = run_in_executor(pool if executor is None else executor, func, *args)
            submitted.set()
            return result

        monkeypatch.setattr(loop, "run_in_executor", submit)
        try:
            await _wait(pause.entered)
            task = asyncio.create_task(server._addon_result("delete_cell"))
            await _wait(submitted)
            await _cancel(task)
            assert opened == []
        finally:
            pause.release.set()
        await blocker
        assert await server._addon_result("get_status") == {"command": "get_status"}

    assert opened == [sock] and sock.requests == ["get_status"]
    assert wire.get_lock_metrics()["acquisitions"] == 1
