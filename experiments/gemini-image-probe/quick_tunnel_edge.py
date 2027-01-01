"""Fixed-destination TCP relay through the local HTTP proxy for cloudflared."""

from __future__ import annotations

import argparse
import asyncio
import logging
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager, suppress

LOOPBACK = "127.0.0.1"
DEFAULT_PORT = 18767
PROXY_PORT = 7897
EDGE = b"region1.v2.argotunnel.com:7844"
CONNECT = b"CONNECT " + EDGE + b" HTTP/1.1\r\nHost: " + EDGE + b"\r\n\r\n"
MAX_HEADER_BYTES = 8192
RELAY_BUFFER_BYTES = 16384
MAX_CONNECTIONS = 16
CONNECT_TIMEOUT = 5.0
HEADER_TIMEOUT = 8.0
DRAIN_TIMEOUT = 30.0
CLOSE_TIMEOUT = 2.0
LOG = logging.getLogger(__name__)


async def _connect_request(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> bool:
    writer.write(CONNECT)
    await writer.drain()
    header = await reader.readuntil(b"\r\n\r\n")
    if len(header) > MAX_HEADER_BYTES:
        return False
    status = header.partition(b"\r\n")[0].split(b" ", 2)
    return len(status) >= 2 and status[0] in (b"HTTP/1.0", b"HTTP/1.1") and status[1] == b"200"


async def _copy(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
    while data := await reader.read(RELAY_BUFFER_BYTES):
        writer.write(data)
        await asyncio.wait_for(writer.drain(), DRAIN_TIMEOUT)
    if writer.can_write_eof():
        writer.write_eof()
        await asyncio.wait_for(writer.drain(), DRAIN_TIMEOUT)


async def _bridge(
    client_reader: asyncio.StreamReader,
    client_writer: asyncio.StreamWriter,
    proxy_reader: asyncio.StreamReader,
    proxy_writer: asyncio.StreamWriter,
) -> None:
    pumps = (
        asyncio.create_task(_copy(client_reader, proxy_writer)),
        asyncio.create_task(_copy(proxy_reader, client_writer)),
    )
    try:
        await asyncio.gather(*pumps)
    finally:
        for pump in pumps:
            pump.cancel()
        await asyncio.gather(*pumps, return_exceptions=True)


async def _wait_closed(writer: asyncio.StreamWriter) -> None:
    try:
        await asyncio.wait_for(writer.wait_closed(), CLOSE_TIMEOUT)
    except (OSError, asyncio.TimeoutError, asyncio.CancelledError):
        writer.transport.abort()
        raise


async def _serve_connection(client_reader: asyncio.StreamReader, client_writer: asyncio.StreamWriter) -> None:
    proxy_writer = None
    try:
        try:
            proxy_reader, proxy_writer = await asyncio.wait_for(
                asyncio.open_connection(LOOPBACK, PROXY_PORT, limit=MAX_HEADER_BYTES), CONNECT_TIMEOUT
            )
        except (OSError, asyncio.TimeoutError):
            LOG.warning("Edge relay: local proxy connection failed or timed out")
            return
        try:
            accepted = await asyncio.wait_for(_connect_request(proxy_reader, proxy_writer), HEADER_TIMEOUT)
        except (OSError, asyncio.IncompleteReadError, asyncio.LimitOverrunError, asyncio.TimeoutError):
            accepted = False
        if not accepted:
            LOG.warning("Edge relay: local proxy rejected or did not complete CONNECT")
            return
        # A reset or a stalled write closes both sides; never log tunnel bytes.
        with suppress(OSError, asyncio.TimeoutError):
            await _bridge(client_reader, client_writer, proxy_reader, proxy_writer)
    finally:
        streams = (client_writer, proxy_writer) if proxy_writer is not None else (client_writer,)
        for writer in streams:
            writer.close()
        await asyncio.gather(*(_wait_closed(writer) for writer in streams), return_exceptions=True)


@asynccontextmanager
async def relay_server(port: int) -> AsyncIterator[asyncio.Server]:
    active: dict[asyncio.Task[None], asyncio.StreamWriter] = {}
    closing = False

    def finished(task: asyncio.Task[None]) -> None:
        active.pop(task, None)
        if not task.cancelled() and task.exception() is not None:
            LOG.warning("Edge relay: internal connection failure")

    def accept(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        if closing or len(active) >= MAX_CONNECTIONS:
            writer.close()
            return
        task = asyncio.create_task(_serve_connection(reader, writer))
        active[task] = writer
        task.add_done_callback(finished)

    server = await asyncio.start_server(accept, LOOPBACK, port, limit=RELAY_BUFFER_BYTES)
    try:
        yield server
    finally:
        closing = True
        server.close()
        connections = tuple(active.items())
        for task, writer in connections:
            writer.close()
            task.cancel()
        await asyncio.gather(*(task for task, _ in connections), return_exceptions=True)
        await server.wait_closed()


async def _run(port: int) -> None:
    async with relay_server(port):
        await asyncio.Event().wait()


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--port", type=int, default=DEFAULT_PORT, help="loopback TCP port (default: %(default)s)")
    args = parser.parse_args()
    if not 1 <= args.port <= 65535:
        parser.error("--port must be between 1 and 65535")
    try:
        asyncio.run(_run(args.port))
    except KeyboardInterrupt:
        pass
    except OSError:
        parser.exit(1, "Edge relay: could not bind the loopback listener\n")


if __name__ == "__main__":
    main()
