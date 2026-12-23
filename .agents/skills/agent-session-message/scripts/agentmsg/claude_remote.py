"""Reach the user's Claude Code sessions beyond this machine, over Claude's sessions API.

    find(name=None) -> [RemoteSession]    active Remote Control and cloud sessions of this account
    send(session_id, text, sender)        post a peer message; returns its id

This is the route Claude Code's own ``SendMessage`` takes to another machine. The API is not
documented; the event below has the shape ``SendMessage`` was observed to post (2.1.354).

The login is the one Claude Code keeps in ``~/.claude/.credentials.json``, read on every call and
sent to ``API`` alone. It is never refreshed here: a refresh rotates the stored token, and Claude
Code owns that file.

Standard library only.
"""

from __future__ import annotations

import json
import os
import re
import time
import urllib.error
import urllib.parse
import urllib.request
import uuid
from dataclasses import dataclass
from pathlib import Path

from .errors import SendError

SDK = "claude"
API = "https://api.anthropic.com"
CREDENTIALS = Path.home() / ".claude" / ".credentials.json"
TIMEOUT_SECONDS = 20.0
#: Stops a cursor that never ends; at 100 rows a page this is far past any real account.
MAX_PAGES = 20
SIGN_IN = "open Claude Code on this machine so it renews its claude.ai login, then try again"

#: One session has two spellings: ``session_X`` in Claude Code, ``cse_X`` in the API.
_ID = re.compile(r"(?:bridge:)?(?:session|cse)_([A-Za-z0-9]+)")
_ENVELOPE_END = "</cross-session-message"


@dataclass(frozen=True)
class RemoteSession:
    id: str
    name: str
    sdk: str
    host: str
    status: str
    accepts_messages: bool

    def describe(self) -> str:
        refusing = "" if self.accepts_messages else " (cannot receive messages)"
        return f"{self.id}  [{self.sdk}] {self.name!r} {self.status} {self.host}{refusing}"


@dataclass(frozen=True)
class RemoteSender:
    """Who a remote recipient is told the message is from.

    ``bridge_id`` is the reply address, None when the sender is not on Remote Control.
    ``mode`` is the sender's real permission class, ``bypass`` or ``prompting``, None when unknown.
    The recipient's approval gate relies on it, so it is never guessed.
    """

    name: str
    bridge_id: str | None
    mode: str | None


def normalize(session_id: str) -> str | None:
    """The ``session_X`` spelling of a remote id, or None when it is not a remote id."""
    match = _ID.fullmatch(session_id)
    return f"session_{match[1]}" if match else None


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    """urllib would carry the Authorization header along to wherever a redirect points."""

    def redirect_request(self, *args, **kwargs):
        return None


_opener = urllib.request.build_opener(_NoRedirect)


def _access_token() -> str:
    try:
        login = json.loads(CREDENTIALS.read_text(encoding="utf-8"))["claudeAiOauth"]
        token, expires_at = login["accessToken"], login["expiresAt"] / 1000
    except (OSError, ValueError, KeyError, TypeError) as exc:
        raise SendError(f"no claude.ai login in {CREDENTIALS}; {SIGN_IN}") from exc
    if expires_at <= time.time():
        raise SendError(f"the claude.ai login in {CREDENTIALS} has expired; {SIGN_IN}")
    return token


def _call(path: str, body: dict | None = None) -> dict:
    request = urllib.request.Request(
        API + path,
        data=None if body is None else json.dumps(body).encode("utf-8"),
        headers={"Authorization": f"Bearer {_access_token()}",
                 "anthropic-version": "2023-06-01", "Content-Type": "application/json"},
    )
    try:
        with _opener.open(request, timeout=TIMEOUT_SECONDS) as response:
            reply = json.loads(response.read() or b"{}")
    except urllib.error.HTTPError as exc:
        if exc.code == 401:
            raise SendError(f"the sessions API rejected this machine's login; {SIGN_IN}") from exc
        detail = exc.read().decode("utf-8", "replace")[:300]
        raise SendError(f"the sessions API answered HTTP {exc.code}: {detail}") from exc
    except (OSError, ValueError) as exc:
        raise SendError(f"no usable answer from the sessions API: {exc}") from exc
    if not isinstance(reply, dict):
        raise SendError("the sessions API answered in an unknown format")
    return reply


def _session(row: dict) -> RemoteSession:
    connected = row.get("connection_status") == "connected"
    cloud = row.get("environment_kind") != "bridge"
    inbound = (row.get("external_metadata") or {}).get("cross_session_inbound")
    return RemoteSession(
        id=normalize(row["id"]) or row["id"], name=row.get("title") or "", sdk=SDK,
        host="cloud" if cloud else "remote-control",
        status=row.get("worker_status") or "unknown" if connected or cloud else "offline",
        accepts_messages=inbound in (None, "available"),
    )


def find(name: str | None = None) -> list[RemoteSession]:
    """Active sessions of this account beyond a local inbox, optionally filtered by exact name."""
    sessions: list[RemoteSession] = []
    query = {"limit": "100", "statuses": "active"}
    for _ in range(MAX_PAGES):
        page = _call("/v1/code/sessions?" + urllib.parse.urlencode(query))
        try:
            sessions += [_session(row) for row in page["data"]]
        except (KeyError, TypeError, AttributeError) as exc:
            raise SendError("the sessions API listed sessions in an unknown format") from exc
        if not page.get("next_cursor"):
            break
        query["cursor"] = page["next_cursor"]
    return [s for s in sessions if name is None or s.name == name]


def _settings_files() -> list[Path]:
    managed = (Path(os.environ.get("ProgramFiles", r"C:\Program Files")) / "ClaudeCode"
               if os.name == "nt" else Path("/etc/claude-code"))
    project = Path.cwd() / ".claude"
    return [managed / "managed-settings.json", Path.home() / ".claude" / "settings.json",
            project / "settings.json", project / "settings.local.json"]


def _refuse_if_isolated() -> None:
    """``isolatePeerMachines`` asks for the user's approval per send, which a script cannot get."""
    for path in _settings_files():
        try:
            settings = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        if isinstance(settings, dict) and settings.get("isolatePeerMachines") is True:
            raise SendError(f"isolatePeerMachines in {path} requires the user's approval for each "
                            "message beyond this machine; send with Claude Code's SendMessage")


def _event(session_id: str, message_id: str, text: str, sender: RemoteSender) -> dict:
    name = re.sub(r'["<>\r\n]', " ", sender.name).strip()
    address = f"bridge:{sender.bridge_id}" if sender.bridge_id else None
    attributes = {"from": address, "from-name": name, "from-mode": sender.mode}
    opening = "".join(f' {key}="{value}"' for key, value in attributes.items() if value)
    origin = {"kind": "peer", "from": address or "unknown", "name": name,
              "fromMode": sender.mode, "body": text}
    return {
        "type": "user", "uuid": str(uuid.uuid4()), "session_id": session_id,
        "parent_tool_use_id": None, "msgV": 1, "msg_id": message_id,
        "message": {"role": "user", "content":
                    f"<cross-session-message{opening}>\n{text}\n</cross-session-message>"},
        "origin": {key: value for key, value in origin.items() if value},
    }


def send(session_id: str, text: str, sender: RemoteSender) -> str:
    """Post *text* to a remote session as a peer message. Returns the message id."""
    _refuse_if_isolated()
    if _ENVELOPE_END in text:
        raise SendError(f"the text contains {_ENVELOPE_END!r}, which would end its envelope early")
    target = next((s for s in find() if s.id == normalize(session_id)), None)
    if target is None:
        raise SendError(f"no active remote Claude Code session with id {session_id!r}")
    if not target.accepts_messages:
        raise SendError(f"{target.name!r} is set to receive no cross-session messages")
    message_id = str(uuid.uuid4())
    api_id = target.id.replace("session_", "cse_", 1)
    try:
        _call(f"/v1/code/sessions/{api_id}/events",
              {"events": [{"payload": _event(target.id, message_id, text, sender)}]})
    except SendError as exc:
        if isinstance(exc.__cause__, (OSError, ValueError)) and not isinstance(
                exc.__cause__, urllib.error.HTTPError):
            raise SendError(f"{exc}; the message may have arrived, so do not resend it") from exc
        raise
    return message_id
