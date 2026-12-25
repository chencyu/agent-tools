"""Protocol clients for the Copilot runtime's hosts, each over an :mod:`endpoint` stream.

    WebSocket  RFC 6455 text frames; the App's and VS Code's transport
    LspRpc     JSON-RPC 2.0 with ``Content-Length`` framing; the CLI's ``--ui-server``
    Ahp        VS Code's agent host protocol: JSON-RPC over a WebSocket
"""

from __future__ import annotations

import base64
import hashlib
import itertools
import json
import os
import struct
import time
import uuid
from typing import Any, Iterator

from .endpoint import Endpoint, Stream
from .errors import SendError

_WS_GUID = "258EAFA5-E914-47DA-95CA-C5AB0DC85B11"
_AHP_ROOT = "ahp-root://"
_AHP_VERSION = "0.10.0"


class WebSocket:
    """Minimal RFC 6455 text-frame client."""

    def __init__(self, stream: Stream, authority: str, path: str, origin: str | None = None,
                 timeout: float = 15.0):
        self._s = stream
        self._buf = b""
        self._timeout = timeout
        key = base64.b64encode(os.urandom(16)).decode()
        lines = [
            f"GET {path} HTTP/1.1", f"Host: {authority}", "Upgrade: websocket",
            "Connection: Upgrade", f"Sec-WebSocket-Key: {key}", "Sec-WebSocket-Version: 13",
        ]
        if origin:
            lines.append(f"Origin: {origin}")
        self._s.sendall(("\r\n".join(lines) + "\r\n\r\n").encode())
        head = b""
        while b"\r\n\r\n" not in head:
            chunk = self._s.recv(4096)
            if not chunk:
                raise SendError("connection closed during the WebSocket handshake")
            head += chunk
        header, _, self._buf = head.partition(b"\r\n\r\n")
        status = header.decode("latin1").split("\r\n")[0]
        if "101" not in status:
            raise SendError(f"WebSocket upgrade rejected: {status}")
        expected = base64.b64encode(hashlib.sha1((key + _WS_GUID).encode()).digest()).decode()
        if expected.encode() not in header:
            raise SendError("Sec-WebSocket-Accept mismatch; this is not the peer we expect")

    @classmethod
    def open(cls, endpoint: Endpoint, path: str, origin: str | None = None,
             timeout: float = 15.0) -> WebSocket:
        stream = endpoint.connect(timeout)
        try:
            return cls(stream, endpoint.authority, path, origin, timeout)
        except BaseException:
            stream.close()
            raise

    def send_json(self, payload: dict[str, Any]) -> None:
        data = json.dumps(payload).encode()
        mask = os.urandom(4)
        n = len(data)
        if n < 126:
            header = struct.pack("!BB", 0x81, 0x80 | n)
        elif n < 1 << 16:
            header = struct.pack("!BBH", 0x81, 0x80 | 126, n)
        else:
            header = struct.pack("!BBQ", 0x81, 0x80 | 127, n)
        self._s.sendall(header + mask + bytes(b ^ mask[i % 4] for i, b in enumerate(data)))

    def messages(self, timeout: float | None = None) -> Iterator[dict[str, Any]]:
        deadline = time.monotonic() + (self._timeout if timeout is None else timeout)
        while True:
            frame = self._take()
            if frame is None:
                if time.monotonic() >= deadline:
                    return
                try:
                    chunk = self._s.recv(65536)
                except OSError:
                    return
                if not chunk:
                    return
                self._buf += chunk
                continue
            opcode, payload = frame
            if opcode == 0x8:
                return
            if opcode != 0x1:
                continue
            try:
                yield json.loads(payload.decode("utf-8"))
            except (UnicodeDecodeError, json.JSONDecodeError):
                continue

    def _take(self) -> tuple[int, bytes] | None:
        buf = self._buf
        if len(buf) < 2:
            return None
        opcode, length, offset = buf[0] & 0x0F, buf[1] & 0x7F, 2
        if length == 126:
            if len(buf) < 4:
                return None
            length, offset = struct.unpack("!H", buf[2:4])[0], 4
        elif length == 127:
            if len(buf) < 10:
                return None
            length, offset = struct.unpack("!Q", buf[2:10])[0], 10
        if len(buf) < offset + length:
            return None
        self._buf = buf[offset + length:]
        return opcode, buf[offset:offset + length]

    def close(self) -> None:
        try:
            self._s.sendall(struct.pack("!BB", 0x88, 0x80) + os.urandom(4))
        except OSError:
            pass
        try:
            self._s.close()
        except OSError:
            pass


class LspRpc:
    """JSON-RPC 2.0 with ``Content-Length`` framing, as the CLI's server speaks."""

    def __init__(self, stream: Stream):
        self._s = stream
        self._buf = b""
        self._ids = itertools.count(1)

    @classmethod
    def open(cls, endpoint: Endpoint, timeout: float = 8.0) -> LspRpc:
        rpc = cls(endpoint.connect(timeout))
        try:
            rpc.request("connect", {})
        except BaseException:
            rpc.close()
            raise
        return rpc

    def request(self, method: str, params: dict[str, Any]) -> Any:
        rid = next(self._ids)
        body = json.dumps({"jsonrpc": "2.0", "id": rid, "method": method,
                           "params": params}).encode()
        self._s.sendall(b"Content-Length: %d\r\n\r\n" % len(body) + body)
        while True:
            message = self._next()
            if message.get("id") != rid:
                continue
            if "error" in message:
                raise SendError(f"{method}: {message['error'].get('message')}")
            return message.get("result")

    def _next(self) -> dict[str, Any]:
        while True:
            head, sep, rest = self._buf.partition(b"\r\n\r\n")
            if sep:
                raw_length = next((line.split(b":", 1)[1] for line in head.split(b"\r\n")
                                   if line.lower().startswith(b"content-length:")), None)
                if raw_length is not None:
                    try:
                        length = int(raw_length)
                    except ValueError as exc:
                        raise SendError("the endpoint returned an invalid Content-Length header") from exc
                    if length < 0:
                        raise SendError("the endpoint returned a negative Content-Length header")
                    if len(rest) >= length:
                        self._buf = rest[length:]
                        try:
                            message = json.loads(rest[:length].decode("utf-8"))
                        except (UnicodeDecodeError, ValueError) as exc:
                            raise SendError("the endpoint did not return valid JSON-RPC") from exc
                        if not isinstance(message, dict):
                            raise SendError("the endpoint did not return a JSON-RPC object")
                        return message
            chunk = self._s.recv(65536)
            if not chunk:
                raise SendError("the CLI server closed the connection")
            self._buf += chunk

    def close(self) -> None:
        try:
            self._s.close()
        except OSError:
            pass


class Ahp:
    """VS Code's agent host protocol, after its ``initialize`` handshake."""

    def __init__(self, ws: WebSocket):
        self.ws = ws
        self._ids = itertools.count(1)

    @classmethod
    def open(cls, endpoint: Endpoint, path: str, timeout: float = 15.0) -> Ahp:
        ahp = cls(WebSocket.open(endpoint, path, timeout=timeout))
        try:
            ahp.request("initialize", {
                "channel": _AHP_ROOT, "protocolVersions": [_AHP_VERSION],
                "clientId": f"agentmsg-{uuid.uuid4()}",
                "clientInfo": {"name": "agentmsg", "version": "3.0.0"},
            })
        except BaseException:
            ahp.close()
            raise
        return ahp

    def request(self, method: str, params: dict[str, Any]) -> dict[str, Any]:
        rid = next(self._ids)
        self.ws.send_json({"jsonrpc": "2.0", "id": rid, "method": method, "params": params})
        for message in self.ws.messages():
            if message.get("id") != rid:
                continue
            if "error" in message:
                raise SendError(f"{method}: {message['error'].get('message')}")
            return message.get("result") or {}
        raise SendError(f"no reply to {method!r}")

    def notify(self, method: str, params: dict[str, Any]) -> None:
        self.ws.send_json({"jsonrpc": "2.0", "method": method, "params": params})

    def sessions(self) -> list[dict[str, Any]]:
        items, cursor = [], None
        while True:
            params: dict[str, Any] = {"channel": _AHP_ROOT, "limit": 100}
            if cursor:
                params["cursor"] = cursor
            result = self.request("listSessions", params)
            items.extend(result.get("items") or [])
            cursor = result.get("nextCursor")
            if not cursor:
                return items

    def close(self) -> None:
        self.ws.close()
