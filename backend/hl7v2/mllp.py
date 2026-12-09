"""
MLLP (Minimal Lower Layer Protocol) listener and sender for IF-04 / IF-10.

Frame: <VT> message <FS><CR>  (0x0B ... 0x1C 0x0D). TLS is enabled when a certificate
and key are configured (HL7_TLS_CERT / HL7_TLS_KEY), as the architecture requires.
Each inbound message is answered with an ACK before the next is read.
"""

from __future__ import annotations

import asyncio
import logging
import ssl
from typing import Awaitable, Callable, Optional

SB, EB, CR = b"\x0b", b"\x1c", b"\x0d"
log = logging.getLogger("icu_mp.mllp")

Handler = Callable[[str], Awaitable[str]]  # raw message -> ACK text


def frame(text: str) -> bytes:
    return SB + text.encode("utf-8") + EB + CR


def _tls(cert: str, key: str) -> Optional[ssl.SSLContext]:
    if not (cert and key):
        return None
    ctx = ssl.create_default_context(ssl.Purpose.CLIENT_AUTH)
    ctx.minimum_version = ssl.TLSVersion.TLSv1_2
    ctx.load_cert_chain(cert, key)
    return ctx


async def serve(handler: Handler, host: str, port: int, cert: str = "", key: str = "") -> asyncio.base_events.Server:
    async def on_conn(reader: asyncio.StreamReader, writer: asyncio.StreamWriter):
        peer = writer.get_extra_info("peername")
        buf = b""
        try:
            while True:
                chunk = await reader.read(65536)
                if not chunk:
                    break
                buf += chunk
                while SB in buf and EB + CR in buf:
                    start = buf.index(SB)
                    end = buf.index(EB + CR, start)
                    raw = buf[start + 1:end].decode("utf-8", errors="replace")
                    buf = buf[end + 2:]
                    reply = await handler(raw)
                    writer.write(frame(reply))
                    await writer.drain()
        except (ConnectionError, asyncio.IncompleteReadError):
            pass
        finally:
            log.debug("MLLP connection from %s closed", peer)
            writer.close()

    server = await asyncio.start_server(on_conn, host, port, ssl=_tls(cert, key))
    log.info("MLLP listener on %s:%s (TLS %s)", host, port, "on" if cert else "off")
    return server


async def send(host: str, port: int, text: str, timeout: float = 10.0, tls: bool = False) -> str:
    """Send one message and return the ACK text."""
    ctx = ssl.create_default_context() if tls else None
    reader, writer = await asyncio.wait_for(asyncio.open_connection(host, port, ssl=ctx), timeout)
    try:
        writer.write(frame(text))
        await writer.drain()
        data = await asyncio.wait_for(reader.readuntil(EB + CR), timeout)
        return data.strip(SB + EB + CR).decode("utf-8", errors="replace")
    finally:
        writer.close()
