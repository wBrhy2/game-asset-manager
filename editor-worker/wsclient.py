"""Minimal RFC 6455 WebSocket client (text frames only).

The worker needs one small control socket to GAM and should not drag a
package into the browser runtime image, so this file implements just the
client half: an HTTP/1.1 upgrade over an asyncio stream, masked frames,
ping/pong and close. No extensions, no compression, no permessage-deflate.
wss:// uses asyncio's default TLS context.
"""
import asyncio
import base64
import hashlib
import os
import ssl
import struct
from urllib.parse import urlsplit

GUID = "258EAFA5-E914-47DA-95CA-C5AB0DC85B11"

OP_CONT, OP_TEXT, OP_BINARY, OP_CLOSE, OP_PING, OP_PONG = 0, 1, 2, 8, 9, 10


class WSError(Exception):
    """The socket could not be opened or the peer misbehaved."""


class WSClosed(WSError):
    """The peer closed the socket (or dropped the connection)."""

    def __init__(self, code=None, reason=""):
        self.code, self.reason = code, reason
        super().__init__(f"websocket closed ({code or 'no code'}) "
                         f"{reason}".strip())


class WSClient:
    def __init__(self, reader, writer):
        self._reader, self._writer = reader, writer
        self._frag = b""
        self._frag_op = None
        self.closed = False

    @classmethod
    async def connect(cls, url: str, headers: dict | None = None,
                      timeout: float = 15.0) -> "WSClient":
        parts = urlsplit(url)
        secure = parts.scheme == "wss"
        host = parts.hostname or "localhost"
        port = parts.port or (443 if secure else 80)
        target = parts.path or "/"
        if parts.query:
            target += "?" + parts.query
        ctx = ssl.create_default_context() if secure else None
        reader, writer = await asyncio.wait_for(
            asyncio.open_connection(host, port, ssl=ctx,
                                    server_hostname=host if secure else None),
            timeout)
        key = base64.b64encode(os.urandom(16)).decode()
        lines = [f"GET {target} HTTP/1.1", f"Host: {host}:{port}",
                 "Upgrade: websocket", "Connection: Upgrade",
                 f"Sec-WebSocket-Key: {key}", "Sec-WebSocket-Version: 13"]
        for name, value in (headers or {}).items():
            lines.append(f"{name}: {value}")
        writer.write(("\r\n".join(lines) + "\r\n\r\n").encode())
        await writer.drain()
        try:
            head = await asyncio.wait_for(reader.readuntil(b"\r\n\r\n"), timeout)
        except (asyncio.IncompleteReadError, asyncio.LimitOverrunError,
                asyncio.TimeoutError) as exc:
            writer.close()
            raise WSError(f"no websocket handshake answer: {exc}") from exc
        status = head.split(b"\r\n", 1)[0].decode("latin-1")
        if " 101 " not in status + " ":
            writer.close()
            raise WSError(f"the server refused the upgrade: {status}")
        fields = {}
        for line in head.decode("latin-1").split("\r\n")[1:]:
            if ":" in line:
                name, value = line.split(":", 1)
                fields[name.strip().lower()] = value.strip()
        expect = base64.b64encode(
            hashlib.sha1((key + GUID).encode()).digest()).decode()
        if fields.get("sec-websocket-accept") != expect:
            writer.close()
            raise WSError("bad Sec-WebSocket-Accept in the handshake")
        return cls(reader, writer)

    # ------------------------------------------------------------ frames
    async def _read_exact(self, n: int) -> bytes:
        try:
            return await self._reader.readexactly(n)
        except asyncio.IncompleteReadError as exc:
            self.closed = True
            raise WSClosed(None, "the peer dropped the connection") from exc

    async def _frame(self, opcode: int, data: bytes) -> None:
        if self.closed:
            raise WSClosed(None, "the socket is already closed")
        header = bytearray([0x80 | opcode])       # FIN, one frame
        n = len(data)
        if n < 126:
            header.append(0x80 | n)
        elif n < 1 << 16:
            header.append(0x80 | 126)
            header += struct.pack("!H", n)
        else:
            header.append(0x80 | 127)
            header += struct.pack("!Q", n)
        mask = os.urandom(4)
        header += mask
        body = bytes(b ^ mask[i % 4] for i, b in enumerate(data))
        self._writer.write(bytes(header) + body)
        await self._writer.drain()

    async def send(self, text: str) -> None:
        await self._frame(OP_TEXT, text.encode("utf-8"))

    async def recv(self) -> str:
        """The next text message. Pings are answered, pongs skipped."""
        while True:
            b1, b2 = await self._read_exact(2)
            fin, opcode = b1 & 0x80, b1 & 0x0F
            length = b2 & 0x7F
            if length == 126:
                length = struct.unpack("!H", await self._read_exact(2))[0]
            elif length == 127:
                length = struct.unpack("!Q", await self._read_exact(8))[0]
            mask = await self._read_exact(4) if b2 & 0x80 else None
            data = await self._read_exact(length)
            if mask:
                data = bytes(b ^ mask[i % 4] for i, b in enumerate(data))
            if opcode == OP_PING:
                await self._frame(OP_PONG, data)
                continue
            if opcode == OP_PONG:
                continue
            if opcode == OP_CLOSE:
                self.closed = True
                code = (struct.unpack("!H", data[:2])[0]
                        if len(data) >= 2 else None)
                raise WSClosed(code, data[2:].decode("utf-8", "replace"))
            if opcode in (OP_TEXT, OP_BINARY, OP_CONT):
                if opcode != OP_CONT:
                    self._frag_op = opcode
                self._frag += data
                if not fin:
                    continue
                payload, op = self._frag, self._frag_op
                self._frag, self._frag_op = b"", None
                if op == OP_TEXT:
                    return payload.decode("utf-8")
                continue                      # binary is not used here

    async def close(self) -> None:
        if not self.closed:
            try:
                await self._frame(OP_CLOSE, struct.pack("!H", 1000))
            except (WSError, ConnectionError, OSError):
                pass
            self.closed = True
        self._writer.close()
        try:
            await self._writer.wait_closed()
        except (ConnectionError, OSError):
            pass
