"""Exercise the fixed CONNECT relay using only ephemeral local sockets."""

import asyncio
from contextlib import asynccontextmanager

import pytest
import quick_tunnel_edge as edge

REQUEST = b"CONNECT region1.v2.argotunnel.com:7844 HTTP/1.1\r\nHost: region1.v2.argotunnel.com:7844\r\n\r\n"
HEADER_END = b"\r\n\r\n"
OK = b"HTTP/1.1 200 Connection established\r\nProxy-Agent: fake-local\r\n\r\n"
TIMEOUT = 3.0


@asynccontextmanager
async def _fake_proxy_and_relay(monkeypatch, handle):
    tasks = []

    async def fake_proxy(reader, writer):
        try:
            assert await reader.readuntil(HEADER_END) == REQUEST
            await handle(reader, writer)
        finally:
            writer.close()
            await writer.wait_closed()

    def accept(reader, writer):
        tasks.append(asyncio.create_task(fake_proxy(reader, writer)))

    proxy = await asyncio.start_server(accept, "127.0.0.1", 0)
    monkeypatch.setattr(edge, "PROXY_PORT", proxy.sockets[0].getsockname()[1])
    try:
        async with edge.relay_server(0) as relay:
            host, port = relay.sockets[0].getsockname()
            assert host == "127.0.0.1"
            yield port
    finally:
        proxy.close()
        try:
            await asyncio.wait_for(asyncio.gather(*tasks), TIMEOUT)
        finally:
            await proxy.wait_closed()


async def _client(port):
    return await asyncio.wait_for(asyncio.open_connection("127.0.0.1", port), TIMEOUT)


async def _close(writer):
    writer.close()
    await asyncio.wait_for(writer.wait_closed(), TIMEOUT)


@pytest.mark.asyncio
async def test_fixed_connect_preserves_buffered_bytes_and_half_close(monkeypatch):
    client_bytes = bytes(range(256)) * 257  # More than a relay chunk; not decoded or rewritten.
    buffered = b"\x16\x03\x03\x00\xff"
    final_bytes = b"\x00opaque-reply\xff"

    async def handle(reader, writer):
        writer.write(OK + buffered)  # Data in the same write as the CONNECT response.
        await writer.drain()
        assert await reader.read() == client_bytes
        writer.write(final_bytes)  # Can still respond even though the client sent FIN.
        await writer.drain()

    async with _fake_proxy_and_relay(monkeypatch, handle) as port:
        reader, writer = await _client(port)
        try:
            writer.write(client_bytes)
            await writer.drain()
            writer.write_eof()
            assert await asyncio.wait_for(reader.read(), TIMEOUT) == buffered + final_bytes
        finally:
            await _close(writer)


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "reply",
    [
        b"HTTP/1.1 407 not-a-real-secret\r\n\r\nnot-a-real-secret",
        b"HTTP/1.1 2000 not-a-real-secret\r\n\r\n",
        b"HTTP/1.1 200 not-a-real-secret",
        b"HTTP/1.1 200 OK\r\nX-Padding: not-a-real-secret" + b"a" * edge.MAX_HEADER_BYTES + HEADER_END,
    ],
    ids=["proxy-auth-rejected", "different-status", "truncated", "oversized"],
)
async def test_bad_response_is_not_forwarded_or_logged(monkeypatch, caplog, reply):
    async def handle(_reader, writer):
        writer.write(reply)
        await writer.drain()

    async with _fake_proxy_and_relay(monkeypatch, handle) as port:
        reader, writer = await _client(port)
        try:
            assert await asyncio.wait_for(reader.read(), TIMEOUT) == b""
        finally:
            await _close(writer)
    assert "did not complete CONNECT" in caplog.text
    assert "not-a-real-secret" not in caplog.text


@pytest.mark.asyncio
async def test_incomplete_proxy_handshake_times_out_and_closes_both_sockets(monkeypatch, caplog):
    monkeypatch.setattr(edge, "HEADER_TIMEOUT", 0.1)

    async def handle(reader, writer):
        writer.write(b"HTTP/1.1 200 partial-without-terminator")
        await writer.drain()
        assert await reader.read() == b""

    async with _fake_proxy_and_relay(monkeypatch, handle) as port:
        reader, writer = await _client(port)
        try:
            assert await asyncio.wait_for(reader.read(), TIMEOUT) == b""
        finally:
            await _close(writer)
    assert "did not complete CONNECT" in caplog.text


@pytest.mark.asyncio
async def test_connection_cap_and_server_exit_cancel_an_open_tunnel(monkeypatch):
    monkeypatch.setattr(edge, "MAX_CONNECTIONS", 1)
    calls = 0

    async def handle(reader, writer):
        nonlocal calls
        calls += 1
        writer.write(OK + b"ready")
        await writer.drain()
        assert await reader.read() == b""

    writer = None
    try:
        async with _fake_proxy_and_relay(monkeypatch, handle) as port:
            reader, writer = await _client(port)
            assert await asyncio.wait_for(reader.readexactly(5), TIMEOUT) == b"ready"
            rejected, other_writer = await _client(port)
            try:
                assert await asyncio.wait_for(rejected.read(), TIMEOUT) == b""
            finally:
                await _close(other_writer)
        assert calls == 1
        assert await asyncio.wait_for(reader.read(), TIMEOUT) == b""
    finally:
        if writer is not None:
            await _close(writer)
