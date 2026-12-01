"""Where a local peer listens, and how to open a byte stream to it.

Every peer this tool talks to is one of two things: a TCP address, or a path that is a named pipe
on Windows and a Unix socket elsewhere. An endpoint knows its own kind, so callers hold an address
and ask it to connect instead of choosing a transport.
"""

from __future__ import annotations

import os
import socket
from dataclasses import dataclass
from typing import Protocol


class Stream(Protocol):
    """A duplex byte stream; a socket already is one."""

    def sendall(self, data: bytes) -> None: ...

    def recv(self, size: int) -> bytes: ...

    def close(self) -> None: ...


class _Pipe:
    """A Windows named pipe, which is a file and has no read timeout."""

    def __init__(self, path: str):
        self._file = open(path, "r+b", buffering=0)

    def sendall(self, data: bytes) -> None:
        self._file.write(data)

    def recv(self, size: int) -> bytes:
        return self._file.read(size)

    def close(self) -> None:
        self._file.close()


@dataclass(frozen=True)
class Tcp:
    host: str
    port: int

    @property
    def authority(self) -> str:
        return f"{self.host}:{self.port}"

    def connect(self, timeout: float) -> Stream:
        return socket.create_connection((self.host, self.port), timeout=timeout)


@dataclass(frozen=True)
class LocalPath:
    path: str

    @property
    def authority(self) -> str:
        return "localhost"

    def connect(self, timeout: float) -> Stream:
        if os.name == "nt":
            return _Pipe(self.path)
        sock = socket.socket(socket.AF_UNIX)
        try:
            sock.settimeout(timeout)
            sock.connect(self.path)
        except BaseException:
            sock.close()
            raise
        return sock


Endpoint = Tcp | LocalPath
