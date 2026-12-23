"""Reach the user's GitHub Copilot sessions beyond this machine.

Two transports, matching what current Copilot clients actually support:

    remote-cli     AHP 1.1 over Azure Web PubSub (``/environments`` + ``/environments/<id>/connect``)
    remote-vscode  with RFC 9180 HPKE challenge-bound ``authenticate`` (requires ``cryptography`` in
                   the skill's ``.venv``). Reaches Copilot CLI 1.0.110+ shared via ``/remote on``
                   (github/copilot-cli#5528) and VS Code shared as a GitHub Environment (Remote
                   Connections -> GitHub Environment), both without forking local UI.
    remote-app     Mission Control ``POST /tasks/<task_id>/steer`` for Copilot App sessions, which
                   deliver directly into the open desktop app window without forking.

Authentication reads the GitHub login Copilot itself stores (``$COPILOT_HOME/config.json``
``authTokens``, falling back to Copilot CLI's Windows Credential Manager entry) on every call and
sends the token to ``API`` alone with redirects disabled. No token is cached or written anywhere.

Standard library only, except ``cryptography`` (loaded lazily only for AHP ``authenticate``).
"""

from __future__ import annotations

import base64
import ctypes
import hashlib
import hmac
import json
import os
import re
import socket
import ssl
import struct
import time
import urllib.error
import urllib.request
import uuid
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Iterator
from urllib.parse import quote, urlparse

from .errors import SendError

SDK = "copilot"
API = "https://api.github.com/cmc_internal/api/agents"
COPILOT_HOME = Path(os.environ.get("COPILOT_HOME") or Path.home() / ".copilot")
CONFIG = COPILOT_HOME / "config.json"
TIMEOUT_SECONDS = 20.0
_AHP_ROOT = "ahp-root://"
_AHP_VERSION = "1.1.0"
_HPKE_ALG = "hpke-x25519-hkdf-sha256-aes256gcm"
_GITHUB_API = "https://api.github.com"
_SESSION_SCHEME = "ahp-session:/"
_ECHO_SECONDS = 10.0
SIGN_IN = "run `copilot login` on this machine so Copilot stores its GitHub login, then try again"


@dataclass(frozen=True)
class RemoteSession:
    """One reachable remote Copilot session.

    ``id`` is the route identifier (AHP session UUID for ``remote-cli``, Mission Control task UUID
    for ``remote-app``). ``session_id`` is always the SDK session UUID.
    ``env_id`` is set only for AHP-over-AWPS ``remote-cli`` sessions.
    """

    id: str
    session_id: str
    name: str
    sdk: str
    host: str
    status: str
    env_id: str | None = None

    def describe(self) -> str:
        return f"{self.session_id}  [{self.sdk}/{self.host}] {self.name!r} {self.status}"


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    """urllib would carry the Authorization header along to wherever a redirect points."""

    def redirect_request(self, *args, **kwargs):
        return None


_opener = urllib.request.build_opener(_NoRedirect)


# --------------------------------------------------------------------------- #
# auth: read Copilot's own stored GitHub token (no gh CLI required)
# --------------------------------------------------------------------------- #
def _read_config() -> dict[str, Any]:
    try:
        raw = CONFIG.read_text(encoding="utf-8")
    except OSError:
        return {}
    stripped = re.sub(r"^\s*//.*$", "", raw, flags=re.MULTILINE)
    try:
        data = json.loads(stripped)
    except ValueError:
        return {}
    return data if isinstance(data, dict) else {}


def _token_from_config(config: dict[str, Any]) -> str | None:
    tokens = config.get("authTokens")
    if not isinstance(tokens, dict) or not tokens:
        return None
    user = config.get("lastLoggedInUser")
    keys: list[str] = []
    if isinstance(user, dict):
        host, login = user.get("host"), user.get("login")
        if isinstance(host, str) and isinstance(login, str):
            keys += [f"{host}:{login}:github", f"{host}:{login}"]
    keys += [k for k in tokens if k not in keys]
    for key in keys:
        entry = tokens.get(key)
        tok = entry.get("token") if isinstance(entry, dict) else entry
        if isinstance(tok, str) and tok.strip():
            return tok.strip()
    return None


def _token_from_windows_keyring(config: dict[str, Any]) -> str | None:
    if os.name != "nt":
        return None
    user = config.get("lastLoggedInUser")
    if not isinstance(user, dict):
        return None
    host, login = user.get("host"), user.get("login")
    if not (isinstance(host, str) and isinstance(login, str)):
        return None
    from ctypes import wintypes

    class _Credential(ctypes.Structure):
        _fields_ = [
            ("Flags", wintypes.DWORD),
            ("Type", wintypes.DWORD),
            ("TargetName", wintypes.LPWSTR),
            ("Comment", wintypes.LPWSTR),
            ("LastWritten", wintypes.FILETIME),
            ("CredentialBlobSize", wintypes.DWORD),
            ("CredentialBlob", ctypes.POINTER(ctypes.c_ubyte)),
            ("Persist", wintypes.DWORD),
            ("AttributeCount", wintypes.DWORD),
            ("Attributes", ctypes.c_void_p),
            ("TargetAlias", wintypes.LPWSTR),
            ("UserName", wintypes.LPWSTR),
        ]

    advapi32 = ctypes.WinDLL("advapi32", use_last_error=True)
    cred_read = advapi32.CredReadW
    cred_read.argtypes = [wintypes.LPCWSTR, wintypes.DWORD, wintypes.DWORD,
                          ctypes.POINTER(ctypes.POINTER(_Credential))]
    cred_read.restype = wintypes.BOOL
    cred_free = advapi32.CredFree
    cred_free.argtypes = [ctypes.c_void_p]

    for target in (
        f"copilot-cli/{host}:{login}",
        f"{host}:{login}.copilot-cli",
        f"{host}:{login}:github.copilot-cli",
    ):
        pcred = ctypes.POINTER(_Credential)()
        if not cred_read(target, 1, 0, ctypes.byref(pcred)):
            continue
        try:
            raw = bytes(ctypes.string_at(pcred.contents.CredentialBlob,
                                         pcred.contents.CredentialBlobSize))
            decoded = (raw.decode("utf-16-le", "ignore") if b"\x00" in raw[:6]
                       else raw.decode("utf-8", "ignore")).strip("\x00").strip()
            if decoded:
                return decoded
        finally:
            cred_free(pcred)
    return None


def _access_token() -> str:
    config = _read_config()
    token = _token_from_config(config) or _token_from_windows_keyring(config)
    if not token:
        raise SendError(f"no Copilot GitHub login found in {CONFIG} or OS keyring; {SIGN_IN}")
    return token


def _call(
    method: str,
    path: str,
    body: dict[str, Any] | None = None,
    *,
    headers: dict[str, str] | None = None,
) -> tuple[int, dict[str, Any]]:
    req_headers = {
        "Authorization": f"Bearer {_access_token()}",
        "Accept": "application/json",
    }
    data = None
    if body is not None:
        data = json.dumps(body).encode("utf-8")
        req_headers["Content-Type"] = "application/json"
    if headers:
        req_headers.update(headers)
    request = urllib.request.Request(API + path, data=data, headers=req_headers, method=method)
    try:
        with _opener.open(request, timeout=TIMEOUT_SECONDS) as response:
            raw = response.read()
            payload = json.loads(raw) if raw else {}
            if isinstance(payload, list):
                return response.status, {"items": payload}
            if not isinstance(payload, dict):
                raise SendError("the Mission Control API answered in an unknown format")
            return response.status, payload
    except urllib.error.HTTPError as exc:
        if exc.code == 401:
            raise SendError(f"the Mission Control API rejected this Copilot login; {SIGN_IN}") from exc
        detail = exc.read().decode("utf-8", "replace")[:300]
        raise SendError(f"the Mission Control API answered HTTP {exc.code}: {detail}") from exc
    except (OSError, ValueError) as exc:
        raise SendError(f"no usable answer from the Mission Control API: {exc}") from exc


# --------------------------------------------------------------------------- #
# RFC 9180 HPKE Base mode (X25519 + HKDF-SHA256 + AES-256-GCM)
# --------------------------------------------------------------------------- #
def _b64u(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode("ascii")


def _b64d(text: str) -> bytes:
    return base64.b64decode(text + "=" * (-len(text) % 4))


def _hkdf_extract(salt: bytes, ikm: bytes) -> bytes:
    return hmac.new(salt or b"\x00" * 32, ikm, hashlib.sha256).digest()


def _hkdf_expand(prk: bytes, info: bytes, length: int) -> bytes:
    out, block, counter = b"", b"", 1
    while len(out) < length:
        block = hmac.new(prk, block + info + bytes([counter]), hashlib.sha256).digest()
        out += block
        counter += 1
    return out[:length]


def _labeled_extract(suite_id: bytes, salt: bytes, label: bytes, ikm: bytes) -> bytes:
    return _hkdf_extract(salt, b"HPKE-v1" + suite_id + label + ikm)


def _labeled_expand(suite_id: bytes, prk: bytes, label: bytes, info: bytes, length: int) -> bytes:
    return _hkdf_expand(prk, struct.pack("!H", length) + b"HPKE-v1" + suite_id + label + info, length)


def _hpke_seal_token(token: str, key_info: dict[str, Any], resource: str, challenge: str) -> str:
    try:
        from cryptography.hazmat.primitives.asymmetric import x25519
        from cryptography.hazmat.primitives.ciphers.aead import AESGCM
    except ImportError as exc:
        raise SendError(
            "remote Copilot CLI requires `cryptography`; create .venv inside the "
            "agent-session-message skill folder, install cryptography, and run with that python"
        ) from exc
    kem_suite = b"KEM" + struct.pack("!H", 0x0020)
    hpke_suite = b"HPKE" + struct.pack("!HHH", 0x0020, 0x0001, 0x0002)
    recipient_raw = _b64d(key_info["public_key"])
    recipient = x25519.X25519PublicKey.from_public_bytes(recipient_raw)
    ephemeral = x25519.X25519PrivateKey.generate()
    enc = ephemeral.public_key().public_bytes_raw()
    shared_secret = _labeled_expand(
        kem_suite,
        _labeled_extract(kem_suite, b"", b"eae_prk", ephemeral.exchange(recipient)),
        b"shared_secret",
        enc + recipient_raw,
        32,
    )
    ks_ctx = (b"\x00"
              + _labeled_extract(hpke_suite, b"", b"psk_id_hash", b"")
              + _labeled_extract(hpke_suite, b"", b"info_hash", b""))
    secret = _labeled_extract(hpke_suite, shared_secret, b"secret", b"")
    key = _labeled_expand(hpke_suite, secret, b"key", ks_ctx, 32)
    nonce = _labeled_expand(hpke_suite, secret, b"base_nonce", ks_ctx, 12)
    plaintext = json.dumps({
        "cty": "text",
        "value": token,
        "ctx": {
            "purpose": key_info["use"],
            "resource": resource,
            "connection": {
                "challenge": challenge,
                "nonce": os.urandom(16).hex(),
                "issuedAt": int(time.time()),
            },
        },
    }, separators=(",", ":")).encode("utf-8")
    ciphertext = AESGCM(key).encrypt(nonce, plaintext, b"")
    return f"copilot-sealed.v1.{key_info['key_id']}.{_b64u(enc + ciphertext)}"


# --------------------------------------------------------------------------- #
# transport: AHP 1.1 over Azure Web PubSub (remote-cli)
# --------------------------------------------------------------------------- #
class _AwpsAhp:
    """Minimal TLS WebSocket client speaking AHP JSON-RPC over ``json.reliable.webpubsub.azure.v1``."""

    def __init__(self, conn: dict[str, Any]):
        self.client_id: str = conn["client_id"]
        self._groups: dict[str, str] = conn["groups"]
        self._ack = 1
        self._rid = 1
        self._buf = b""
        self._frag = b""
        self._chunks: dict[str, dict[int, bytes]] = {}
        parsed = urlparse(conn["wps_endpoint"])
        path = f"{parsed.path}?access_token={quote(conn['access_token'], safe='')}"
        raw = socket.create_connection((parsed.hostname, parsed.port or 443), timeout=TIMEOUT_SECONDS)
        self._sock = ssl.create_default_context().wrap_socket(raw, server_hostname=parsed.hostname)
        self._sock.settimeout(10.0)
        ws_key = base64.b64encode(os.urandom(16)).decode("ascii")
        self._sock.sendall((
            f"GET {path} HTTP/1.1\r\n"
            f"Host: {parsed.hostname}\r\n"
            "Upgrade: websocket\r\n"
            "Connection: Upgrade\r\n"
            f"Sec-WebSocket-Key: {ws_key}\r\n"
            "Sec-WebSocket-Version: 13\r\n"
            f"Sec-WebSocket-Protocol: {conn['subprotocol']}\r\n\r\n"
        ).encode("ascii"))
        head = b""
        while b"\r\n\r\n" not in head:
            chunk = self._sock.recv(4096)
            if not chunk:
                raise SendError("Web PubSub closed during handshake")
            head += chunk
        header, _, self._buf = head.partition(b"\r\n\r\n")
        status = header.decode("latin1").split("\r\n")[0]
        if "101" not in status:
            raise SendError(f"Web PubSub upgrade rejected: {status}")
        join_ack = self._send_frame({"type": "joinGroup", "group": self._groups["to_client"]})
        for msg in self._recv(4.0):
            if msg.get("type") == "ack" and msg.get("ackId") == join_ack:
                if not msg.get("success"):
                    raise SendError(f"Web PubSub joinGroup failed: {msg}")
                break

    @classmethod
    def open(cls, env_id: str) -> _AwpsAhp:
        _, conn = _call("GET", f"/environments/{env_id}/connect")
        return cls(conn)

    def _send_frame(self, obj: dict[str, Any]) -> int:
        ack_id = self._ack
        self._ack += 1
        data = json.dumps({**obj, "ackId": ack_id}).encode("utf-8")
        mask = os.urandom(4)
        n = len(data)
        if n < 126:
            header = struct.pack("!BB", 0x81, 0x80 | n)
        elif n < 1 << 16:
            header = struct.pack("!BBH", 0x81, 0x80 | 126, n)
        else:
            header = struct.pack("!BBQ", 0x81, 0x80 | 127, n)
        self._sock.sendall(header + mask + bytes(b ^ mask[i % 4] for i, b in enumerate(data)))
        return ack_id

    def _recv(self, timeout: float = 8.0) -> Iterator[dict[str, Any]]:
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            while len(self._buf) >= 2:
                fin = bool(self._buf[0] & 0x80)
                opcode = self._buf[0] & 0x0F
                length, offset = self._buf[1] & 0x7F, 2
                if length == 126:
                    if len(self._buf) < 4:
                        break
                    length, offset = struct.unpack("!H", self._buf[2:4])[0], 4
                elif length == 127:
                    if len(self._buf) < 10:
                        break
                    length, offset = struct.unpack("!Q", self._buf[2:10])[0], 10
                if len(self._buf) < offset + length:
                    break
                payload = self._buf[offset:offset + length]
                self._buf = self._buf[offset + length:]
                if opcode == 0x8:
                    return
                if opcode in (0x0, 0x1):
                    self._frag = (self._frag + payload) if opcode == 0x0 else payload
                    if fin:
                        raw = self._frag
                        self._frag = b""
                        try:
                            yield json.loads(raw.decode("utf-8"))
                        except (UnicodeDecodeError, ValueError):
                            continue
            try:
                chunk = self._sock.recv(65536)
                if not chunk:
                    return
                self._buf += chunk
            except socket.timeout:
                continue

    def _unwrap(self, msg: dict[str, Any]) -> dict[str, Any] | None:
        if msg.get("type") != "message":
            return None
        envelope = msg.get("data")
        if not isinstance(envelope, dict):
            return None
        kind = envelope.get("kind")
        if kind == "message":
            inner = envelope.get("data")
            return inner if isinstance(inner, dict) else None
        if kind == "chunk":
            gid, seq, total, b64 = (envelope.get("group_id"), envelope.get("seq"),
                                    envelope.get("total"), envelope.get("bytes"))
            if not (isinstance(gid, str) and isinstance(seq, int)
                    and isinstance(total, int) and isinstance(b64, str)):
                return None
            parts = self._chunks.setdefault(gid, {})
            parts[seq] = base64.b64decode(b64)
            if len(parts) < total:
                return None
            self._chunks.pop(gid, None)
            try:
                inner = json.loads(b"".join(parts[i] for i in range(total)).decode("utf-8"))
            except (KeyError, UnicodeDecodeError, ValueError):
                return None
            return inner if isinstance(inner, dict) else None
        return None

    def request(self, method: str, params: dict[str, Any], timeout: float = 15.0) -> dict[str, Any]:
        rid = self._rid
        self._rid += 1
        self._send_frame({
            "type": "sendToGroup",
            "group": self._groups["to_host"],
            "dataType": "json",
            "noEcho": True,
            "data": {"kind": "message", "data": {
                "jsonrpc": "2.0", "id": rid, "method": method, "params": params,
            }},
        })
        for msg in self._recv(timeout):
            inner = self._unwrap(msg)
            if inner is None or inner.get("id") != rid:
                continue
            if "error" in inner:
                raise SendError(f"{method}: {inner['error'].get('message')}")
            return inner.get("result") or {}
        raise SendError(f"no reply to AHP {method!r}")

    def notify(self, method: str, params: dict[str, Any]) -> None:
        self._send_frame({
            "type": "sendToGroup",
            "group": self._groups["to_host"],
            "dataType": "json",
            "noEcho": True,
            "data": {"kind": "message", "data": {
                "jsonrpc": "2.0", "method": method, "params": params,
            }},
        })

    def wait_for_echo(self, message_id: str, timeout: float = _ECHO_SECONDS) -> bool:
        for msg in self._recv(timeout):
            inner = self._unwrap(msg)
            if inner is not None and message_id in json.dumps(inner):
                return True
        return False

    def initialize(self) -> dict[str, Any]:
        return self.request("initialize", {
            "channel": _AHP_ROOT,
            "protocolVersions": [_AHP_VERSION],
            "clientId": self.client_id,
            "clientInfo": {"name": "agentmsg", "version": "3.0.0"},
        })

    def close(self) -> None:
        try:
            self._sock.sendall(struct.pack("!BB", 0x88, 0x80) + os.urandom(4))
        except OSError:
            pass
        try:
            self._sock.close()
        except OSError:
            pass


def _describe_ahp_status(value: Any) -> str:
    if not isinstance(value, int):
        return "unknown"
    if value & 24 == 24:
        return "input-needed"
    return "in-progress" if value & 8 else "idle" if value & 1 else "unknown"


def _ahp_host_label(env: dict[str, Any]) -> str:
    slug = (env.get("client") or {}).get("slug") if isinstance(env.get("client"), dict) else None
    if slug == "copilot-vscode":
        return "remote-vscode"
    return "remote-cli"


def _find_ahp_sessions(only_host: str | None = None,
                       target_session_id: str | None = None) -> list[RemoteSession]:
    _, data = _call("GET", "/environments")
    envs = data.get("items") or []
    sessions: list[RemoteSession] = []
    for env in envs:
        if (not isinstance(env, dict) or env.get("kind") != "user-local"
                or env.get("status") != "online"):
            continue
        env_id = env.get("id")
        if not isinstance(env_id, str):
            continue
        host = _ahp_host_label(env)
        if only_host is not None and host != only_host:
            continue
        try:
            client = _AwpsAhp.open(env_id)
        except (OSError, SendError):
            continue
        try:
            client.initialize()
            items = (client.request("listSessions", {"channel": _AHP_ROOT, "limit": 50})
                     .get("items") or [])
        except (OSError, SendError):
            continue
        finally:
            client.close()
        for item in items:
            uri = item.get("resource")
            if not isinstance(uri, str) or not uri.startswith(_SESSION_SCHEME):
                continue
            sid = uri.removeprefix(_SESSION_SCHEME)
            if target_session_id is not None and sid != target_session_id:
                continue
            sessions.append(RemoteSession(
                id=sid,
                session_id=sid,
                name=item.get("title") or "",
                sdk=SDK,
                host=host,
                status=_describe_ahp_status(item.get("status")),
                env_id=env_id,
            ))
            if target_session_id is not None:
                return sessions
    return sessions


def find_vscode_session(session_id: str) -> RemoteSession | None:
    """Return the online ``remote-vscode`` AHP target for *session_id*, if any."""
    sid = session_id.removeprefix(_SESSION_SCHEME)
    found = _find_ahp_sessions(only_host="remote-vscode", target_session_id=sid)
    return found[0] if found else None


def _send_ahp_cli(target: RemoteSession, text: str) -> str:
    if not target.env_id:
        raise SendError(f"missing AHP environment id for {target.session_id!r}")
    _, env_info = _call("GET", f"/environments/{target.env_id}")
    keys = env_info.get("encryption_keys") or []
    hpke_key = next(
        (k for k in keys
         if isinstance(k, dict) and k.get("use") == "auth-token"
         and k.get("algorithm") == _HPKE_ALG),
        None,
    )
    if hpke_key is None:
        raise SendError(f"environment {target.env_id} advertises no {_HPKE_ALG} key")
    client = _AwpsAhp.open(target.env_id)
    try:
        init = client.initialize()
        challenge = ((init.get("_meta") or {}).get("copilot.authChallenge") or {}).get("challenge")
        if not isinstance(challenge, str) or not challenge:
            raise SendError("remote AHP host did not provide a copilot.authChallenge")
        sealed = _hpke_seal_token(_access_token(), hpke_key, _GITHUB_API, challenge)
        client.request("authenticate", {
            "channel": _AHP_ROOT, "resource": _GITHUB_API, "token": sealed,
        })
        client.request("subscribe", {"channel": f"{_SESSION_SCHEME}{target.session_id}"})
        items = (client.request("listSessions", {"channel": _AHP_ROOT, "limit": 50})
                 .get("items") or [])
        chat = next(
            (i.get("defaultChat") for i in items
             if i.get("resource") == f"{_SESSION_SCHEME}{target.session_id}"),
            None,
        )
        if not isinstance(chat, str) or not chat:
            raise SendError(f"remote CLI session {target.session_id!r} exposed no defaultChat")
        client.request("subscribe", {"channel": chat})
        message_id = str(uuid.uuid4())
        # `kind: "queued"` starts foreground work immediately on an idle session without
        # triggering the host's credential-rotation refusal seen with `steering` on idle sessions.
        client.notify("dispatchAction", {
            "channel": chat,
            "clientSeq": 1,
            "action": {
                "type": "chat/pendingMessageSet",
                "kind": "queued",
                "id": message_id,
                "message": {"text": text, "origin": {"kind": "user"}},
            },
        })
        if not client.wait_for_echo(message_id, _ECHO_SECONDS):
            raise SendError(
                f"remote AHP host did not accept the message within {_ECHO_SECONDS:.0f}s; "
                "the message may have arrived, so do not resend it"
            )
        return message_id
    finally:
        client.close()


# --------------------------------------------------------------------------- #
# transport: Mission Control /steer (remote-app only)
# --------------------------------------------------------------------------- #
def _find_app_tasks() -> list[RemoteSession]:
    _, listing = _call("GET", "/tasks?archived=false&per_page=100")
    tasks = listing.get("tasks")
    if not isinstance(tasks, list):
        raise SendError("the Mission Control API listed tasks in an unknown format")
    sessions: list[RemoteSession] = []
    for task in tasks:
        if not isinstance(task, dict):
            continue
        if task.get("archived_at") or task.get("state") == "cancelled":
            continue
        slugs = [c.get("slug", "") for c in (task.get("clients") or []) if isinstance(c, dict)]
        if "copilot-app" not in slugs:
            continue
        task_id = task.get("id")
        if not isinstance(task_id, str):
            continue
        try:
            _, detail = _call("GET", f"/tasks/{task_id}")
        except SendError:
            continue
        task_sessions = detail.get("sessions") or []
        if not task_sessions or not isinstance(task_sessions[0], dict):
            continue
        session_id = task_sessions[0].get("id")
        if not isinstance(session_id, str):
            continue
        try:
            _, session = _call("GET", f"/sessions/{session_id}")
        except SendError:
            continue
        if not session.get("remote_steerable"):
            continue
        sessions.append(RemoteSession(
            id=task_id,
            session_id=session_id,
            name=session.get("name") or task.get("name") or "",
            sdk=SDK,
            host="remote-app",
            status=str(session.get("state") or task.get("state") or "unknown"),
        ))
    return sessions


def _send_app_steer(target: RemoteSession, text: str) -> str:
    message_id = str(uuid.uuid4())
    try:
        _call(
            "POST",
            f"/tasks/{target.id}/steer",
            {"type": "user_message", "content": text},
            headers={"Idempotency-Key": message_id},
        )
    except SendError as exc:
        if isinstance(exc.__cause__, (OSError, ValueError)) and not isinstance(
            exc.__cause__, urllib.error.HTTPError
        ):
            raise SendError(f"{exc}; the message may have arrived, so do not resend it") from exc
        raise
    return message_id


# --------------------------------------------------------------------------- #
# public operations
# --------------------------------------------------------------------------- #
def find(name: str | None = None) -> list[RemoteSession]:
    """Reachable remote Copilot sessions (AHP ``remote-cli``/``remote-vscode`` + steerable ``remote-app``)."""
    sessions = _find_app_tasks() + _find_ahp_sessions()
    return [s for s in sessions if name is None or s.name == name]


def send(session_id: str, text: str) -> str:
    """Deliver *text* to a remote Copilot session. Returns the message id."""
    session_id = session_id.removeprefix(_SESSION_SCHEME)
    target = next(
        (s for s in find() if s.id == session_id or s.session_id == session_id),
        None,
    )
    if target is None:
        raise SendError(f"no reachable remote Copilot session with id {session_id!r}")
    if target.host in ("remote-cli", "remote-vscode"):
        return _send_ahp_cli(target, text)
    return _send_app_steer(target, text)
