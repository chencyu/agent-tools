"""Send a message to a Copilot SDK session.

Two operations, matching :mod:`claude_sdk`:

    find(name=None) -> [Session]      live sessions, optionally by name
    send(session_id, text, mode=...)  queue a message; returns its id

One runtime, three hosts. Each publishes its sessions differently, so a search covers all three:

    app     the desktop app       WebSocket over TCP, ~/.copilot/run/{ws.port,ws.token}
    cli     the standalone CLI    JSON-RPC over TCP with LSP framing, only with --ui-server
    vscode  VS Code's agent host  WebSocket over a named pipe (Windows) or TCP (Remote-SSH Linux),
                                  speaking AHP

A session carries the route that reaches it: the host's address plus whatever that host needs to
deliver, and the delivery itself. ``find`` builds routes and ``send`` only follows one.

VS Code has two harnesses. Only the Copilot harness, whose agent host runs this runtime and names
sessions ``ahp-session:/<uuid>``, has an addressable session; the local harness has none.

Why a CLI session needs ``--ui-server``, established by reading the runtime rather than guessing:
the embedded JSON-RPC server is created only as ``t.uiServer ? {...} : undefined``, from a flag
with no environment binding and no settings key. The App and VS Code satisfy it themselves by
spawning ``copilot --server --stdio``; a CLI a person started by hand has no RPC surface.

Standard library only. The cli host finds its port with ``netstat`` on Windows and ``ss``
elsewhere; the vscode host works wherever VS Code runs an agent host, including a Remote-SSH Linux.
"""

from __future__ import annotations

import itertools
import json
import os
import re
import subprocess
import sys
import threading
import uuid
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Protocol

from . import copilot_remote
from .endpoint import Endpoint, LocalPath, Tcp
from .errors import SendError
from .wire import Ahp, LspRpc, WebSocket

SDK = "copilot"
COPILOT_HOME = Path(os.environ.get("COPILOT_HOME") or Path.home() / ".copilot")
RUN_DIR = COPILOT_HOME / "run"
#: Set by every Copilot host in its agent's shells: the runtime's own id for the session.
ENV_SESSION_ID = "COPILOT_AGENT_SESSION_ID"

_VSCODE_SCHEME = "ahp-session:/"
_VSCODE_PRODUCTS = ("Code", "Code - Insiders")
#: How long VS Code's agent host gets to echo a dispatched message before the send is failed.
_ECHO_SECONDS = 10.0


class Route(Protocol):
    """How to deliver to one session. ``mode`` is the runtime's own word: immediate or enqueue."""

    def send(self, session_id: str, text: str, mode: str) -> str: ...


@dataclass(frozen=True)
class Session:
    """A live session. ``id`` is a bare UUID on every host; ``route`` says how to reach it."""

    id: str
    name: str
    sdk: str
    host: str
    route: Route
    status: str | None = None

    def describe(self) -> str:
        state = f" {self.status}" if self.status else ""
        return f"{self.id}  [{self.sdk}/{self.host}] {self.name!r}{state}"


# --------------------------------------------------------------------------- #
# host: the desktop app
# --------------------------------------------------------------------------- #
def _app_connect(timeout: float = 15.0) -> WebSocket:
    try:
        port = (RUN_DIR / "ws.port").read_text(encoding="utf-8").split()[0]
        token = (RUN_DIR / "ws.token").read_text(encoding="utf-8").split()[0]
    except (OSError, IndexError) as exc:
        raise SendError(f"the Copilot App is not running ({RUN_DIR} has no port/token)") from exc
    ws = WebSocket.open(Tcp("127.0.0.1", int(port)), f"/?token={token}",
                        origin="tauri://localhost", timeout=timeout)
    for _ in ws.messages(1.0):  # drain the greeting burst
        break
    return ws


def _app_request(ws: WebSocket, command: str, reply_type: str | None = None,
                 **params: Any) -> dict[str, Any]:
    """Some App replies echo ``request_id``; others carry only their own ``type``.

    ``session_dispatch_state`` events echo ``request_id`` too, but they report
    progress and arrive before the real reply, so they are skipped.
    """
    rid = str(uuid.uuid4())
    ws.send_json({"type": command, "request_id": rid, **params})
    for message in ws.messages():
        if message.get("type") == "error":
            raise SendError(message.get("message", "unknown error"))
        if message.get("type") == "session_dispatch_state":
            continue
        if message.get("request_id") == rid or message.get("type") == reply_type:
            return message
    raise SendError(f"no reply to {command!r}")


@dataclass(frozen=True)
class _AppRoute:
    def send(self, session_id: str, text: str, mode: str) -> str:
        # Waking a cold session restarts its runtime first, which can outlast the default wait.
        ws = _app_connect(timeout=30.0)
        try:
            reply = _app_request(ws, "send_message", session_id=session_id, prompt=text,
                                 delivery_mode=mode)
        finally:
            ws.close()
        message_id = reply.get("message_id")
        if not message_id:
            raise SendError(f"the App returned no message id: {reply}")
        return message_id


def _app_find() -> list[Session]:
    """Project sessions and general chats; the App lists the two separately."""
    try:
        ws = _app_connect()
    except (OSError, SendError):
        return []
    try:
        workspaces = _app_request(ws, "list_workspaces").get("workspaces") or []
        chats = _app_request(ws, "list_general_chat_sessions",
                             reply_type="general_chat_sessions_list").get("sessions") or []
    except (OSError, SendError):
        return []
    finally:
        ws.close()
    projects = [(w.get("name"), w.get("session") or {}) for w in workspaces]
    entries = [(name, s.get("sessionId"), s.get("isRunning")) for name, s in projects]
    entries += [(c.get("title"), c.get("id"), c.get("isRunning")) for c in chats]
    return [Session(id=sid, name=name or "", sdk=SDK, host="app", route=_AppRoute(),
                    status="in-progress" if running else "idle")
            for name, sid, running in entries if isinstance(sid, str)]


# --------------------------------------------------------------------------- #
# host: the standalone CLI, started with --ui-server
# --------------------------------------------------------------------------- #
def _netstat_listeners() -> list[tuple[Tcp, set[int]]]:
    try:
        out = subprocess.run(["netstat", "-ano", "-p", "TCP"], capture_output=True, text=True,
                             timeout=20).stdout
    except (OSError, subprocess.SubprocessError):
        return []
    listeners = []
    for line in out.splitlines():
        # proto, local, foreign, state, pid. A listener's foreign address is port 0; matching
        # on that rather than the state column survives a localised netstat.
        parts = line.split()
        if len(parts) != 5 or not parts[2].endswith(":0") or not parts[4].isdigit():
            continue
        host, _, port = parts[1].rpartition(":")
        if port.isdigit():
            listeners.append((Tcp(host.strip("[]"), int(port)), {int(parts[4])}))
    return listeners


def _ss_listeners() -> list[tuple[Tcp, set[int]]]:
    try:
        out = subprocess.run(["ss", "-H", "-ltnp"], capture_output=True, text=True,
                             timeout=20).stdout
    except (OSError, subprocess.SubprocessError):
        return []
    listeners = []
    for line in out.splitlines():
        # State, Recv-Q, Send-Q, Local Address:Port, Peer, then users:(("name",pid=N,fd=M)).
        parts = line.split()
        if len(parts) < 6:
            continue
        host, _, port = parts[3].rpartition(":")
        if port.isdigit():
            owners = {int(p) for p in re.findall(r"pid=(\d+)", parts[5])}
            listeners.append((Tcp(host.strip("[]"), int(port)), owners))
    return listeners


def _cli_endpoints() -> list[Tcp]:
    """TCP ports listened on by processes that hold a session open.

    A session's runtime holds ``session-state/<id>/inuse.<pid>.lock``; its ``--ui-server`` is
    whichever port that pid listens on. Nothing else publishes the port.
    """
    pids = {
        int(m["pid"])
        for lock in COPILOT_HOME.glob("session-state/*/inuse.*.lock")
        if (m := re.fullmatch(r"inuse\.(?P<pid>\d+)\.lock", lock.name))
    }
    if not pids:
        return []
    listeners = _netstat_listeners() if os.name == "nt" else _ss_listeners()
    return [endpoint for endpoint, owners in listeners if owners & pids]


def _cli_name(session_id: str) -> str:
    """The session's name as the runtime records it in ``workspace.yaml``.

    ``session.getMetadata`` answers ``{}`` for a live session, so the file is the only source.
    The runtime writes a long name as a YAML block scalar, ``name: |-`` with the text indented on
    the lines after it.
    """
    path = COPILOT_HOME / "session-state" / session_id / "workspace.yaml"
    try:
        lines = path.read_text(encoding="utf-8").splitlines()
    except OSError:
        return ""
    for i, line in enumerate(lines):
        if not line.startswith("name:"):
            continue
        value = line.removeprefix("name:").strip()
        if value not in {"|", "|-", ">", ">-"}:
            return value.strip("'\"")
        block = itertools.takewhile(lambda l: l.startswith((" ", "\t")) or not l, lines[i + 1:])
        return (" " if value.startswith(">") else "\n").join(l.strip() for l in block).strip()
    return ""


@dataclass(frozen=True)
class _CliRoute:
    endpoint: Tcp

    def send(self, session_id: str, text: str, mode: str) -> str:
        rpc = LspRpc.open(self.endpoint)
        try:
            rpc.request("session.resume", {"sessionId": session_id})
            result = rpc.request("session.send", {
                "sessionId": session_id, "prompt": text, "mode": mode,
            }) or {}
        finally:
            rpc.close()
        message_id = result.get("messageId")
        if not message_id:
            raise SendError(f"the CLI returned no message id: {result}")
        return message_id


def _cli_find() -> list[Session]:
    sessions = []
    for endpoint in _cli_endpoints():
        try:
            rpc = LspRpc.open(endpoint, timeout=5.0)
        except (OSError, SendError):
            continue
        try:
            foreground = rpc.request("session.getForeground", {}) or {}
        except (OSError, SendError):
            continue
        finally:
            rpc.close()
        session_id = foreground.get("sessionId")
        if session_id:
            sessions.append(Session(id=session_id, name=_cli_name(session_id), sdk=SDK,
                                    host="cli", route=_CliRoute(endpoint)))
    return sessions


# --------------------------------------------------------------------------- #
# host: VS Code's agent host (the Copilot harness)
# --------------------------------------------------------------------------- #
@dataclass(frozen=True)
class _AgentHost:
    """One running VS Code window's agent host, as its registry entry publishes it."""

    endpoint: Endpoint
    token: str

    def open(self, timeout: float = 15.0) -> Ahp:
        return Ahp.open(self.endpoint, f"/?tkn={self.token}", timeout)


def _user_data_roots() -> list[Path]:
    """Where VS Code keeps user data, which homes the agent-host endpoint registry."""
    if os.environ.get("AGENTMSG_USER_DATA_DIR"):
        return [Path(os.environ["AGENTMSG_USER_DATA_DIR"])]
    if os.name == "nt":
        base = Path(os.environ["APPDATA"]) if os.environ.get("APPDATA") else None
    elif sys.platform == "darwin":
        base = Path.home() / "Library" / "Application Support"
    else:
        base = Path(os.environ.get("XDG_CONFIG_HOME") or Path.home() / ".config")
    return [base / product for product in _VSCODE_PRODUCTS] if base else []


def _agent_host(entry: Any) -> _AgentHost | None:
    """The host a registry entry describes, or None if it is not a schema this tool reads."""
    if not isinstance(entry, dict) or entry.get("schemaVersion") != 2:
        return None
    token, raw = entry.get("connectionToken"), entry.get("endpoint")
    if not (isinstance(token, str) and isinstance(raw, dict)):
        return None
    try:
        endpoint = (Tcp(raw["host"], int(raw["port"])) if raw.get("type") == "tcp"
                    else LocalPath(raw["path"]))
    except (KeyError, TypeError, ValueError):
        return None
    return _AgentHost(endpoint, token)


def _agent_hosts() -> list[_AgentHost]:
    hosts = []
    for root in _user_data_roots():
        for path in sorted((root / "agent-host/local-endpoint/entries").glob("*.json")):
            try:
                host = _agent_host(json.loads(path.read_text(encoding="utf-8")))
            except (OSError, ValueError):
                continue
            if host:
                hosts.append(host)
    return hosts


def _describe_status(value: Any) -> str | None:
    """The agent host's status bitfield: 1 idle, 8 in progress, 16 with 8 input needed,
    64 archived."""
    if not isinstance(value, int):
        return None
    if value & 24 == 24:
        return "input-needed"
    state = "in-progress" if value & 8 else "idle" if value & 1 else None
    return state and state + (" archived" if value & 64 else "")


def _echoed(ws: WebSocket, action_id: str, timeout: float) -> bool:
    """Whether the agent host broadcast the dispatched action back, which it does only once it
    has applied the action to the chat.

    The wait runs on a thread because a read on a Windows named pipe has no timeout.
    """
    seen = threading.Event()

    def watch() -> None:
        for message in ws.messages(timeout):
            params = message.get("params")
            action = params.get("action") if isinstance(params, dict) else None
            if isinstance(action, dict) and action.get("id") == action_id:
                seen.set()
                return

    threading.Thread(target=watch, daemon=True).start()
    return seen.wait(timeout)


@dataclass(frozen=True)
class _VscodeRoute:
    host: _AgentHost
    chat: str

    def send(self, session_id: str, text: str, mode: str) -> str:
        ahp = self.host.open()
        try:
            ahp.request("subscribe", {"channel": self.chat})
            message_id = str(uuid.uuid4())
            ahp.notify("dispatchAction", {
                "channel": self.chat, "clientSeq": 1,
                "action": {
                    "type": "chat/pendingMessageSet",
                    "kind": "steering" if mode == "immediate" else "queued",
                    "id": message_id,
                    "message": {"text": text, "origin": {"kind": "agent"}},
                },
            })
            if not _echoed(ahp.ws, message_id, _ECHO_SECONDS):
                raise SendError(f"VS Code's agent host did not accept the message within "
                                f"{_ECHO_SECONDS:.0f}s")
            return message_id
        finally:
            ahp.close()

    def runtime_ids(self) -> set[str]:
        """Runtime session ids seen in this chat's model-call metadata -- the only place the agent
        host relates its own id to the ``COPILOT_AGENT_SESSION_ID`` its agent's shells carry."""
        try:
            ahp = self.host.open()
        except (OSError, SendError):
            return set()
        try:
            snapshot = json.dumps(ahp.request("subscribe", {"channel": self.chat}))
        except (OSError, SendError):
            return set()
        finally:
            ahp.close()
        return set(re.findall(r'"sdkSessionId": "([^"]+)"', snapshot))


def _vscode_find() -> list[Session]:
    sessions = []
    for host in _agent_hosts():
        try:
            ahp = host.open(timeout=8.0)
        except (OSError, SendError):
            continue
        try:
            summaries = ahp.sessions()
        except (OSError, SendError):
            continue
        finally:
            ahp.close()
        for summary in summaries:
            uri, chat = summary.get("resource"), summary.get("defaultChat")
            if not (isinstance(uri, str) and uri.startswith(_VSCODE_SCHEME)
                    and isinstance(chat, str)):
                continue
            # The App's and CLI's sessions show up here too, flagged external: the agent host
            # only read them from disk, and a message sent through it is accepted and then lost.
            # Their own host is the only route, so they are reachable only while it runs.
            if (summary.get("_meta") or {}).get("vscode.external"):
                continue
            sessions.append(Session(
                id=uri.removeprefix(_VSCODE_SCHEME), name=summary.get("title") or "", sdk=SDK,
                host="vscode", route=_VscodeRoute(host, chat),
                status=_describe_status(summary.get("status")),
            ))
    return sessions


# --------------------------------------------------------------------------- #
# the operations
# --------------------------------------------------------------------------- #
def find(name: str | None = None) -> list[Session]:
    """Live sessions across all three Copilot hosts, optionally filtered by exact name."""
    sessions = _app_find() + _cli_find() + _vscode_find()
    return [s for s in sessions if name is None or s.name == name]


def find_remote(name: str | None = None) -> list[copilot_remote.RemoteSession]:
    """Mission Control sessions beyond this machine; those reachable locally are left out."""
    local_sessions = find()
    local_ids = {s.id for s in local_sessions}
    for s in local_sessions:
        if isinstance(s.route, _VscodeRoute):
            local_ids.update(s.route.runtime_ids())
    return [s for s in copilot_remote.find(name) if s.session_id not in local_ids]


def is_remote(session_id: str) -> bool:
    session_id = session_id.removeprefix(_VSCODE_SCHEME)
    return not any(s.id == session_id for s in find())


def send(session_id: str, text: str, *, mode: str = "immediate") -> str:
    """Queue *text* for the session with this id. Returns the message id.

    ``mode`` is the runtime's own word, and the default matches plain Enter in the input box:

        immediate  "steer" -- taken at the target's next boundary, together with every other
                   pending steer.
        enqueue    "queue" -- Ctrl+Enter. The runtime hands the agent exactly ONE queued item per
                   turn, so a burst becomes a backlog.
    """
    session_id = session_id.removeprefix(_VSCODE_SCHEME)
    session = next((s for s in find() if s.id == session_id), None)
    if session is None:
        raise SendError(f"no live Copilot session with id {session_id!r}")
    if session.host == "vscode":
        try:
            remote_target = copilot_remote.find_vscode_session(session.id)
        except SendError:
            remote_target = None
        if remote_target is not None:
            # VS Code binds a credential principal once a session receives a remote AHP turn;
            # subsequent local IPC turns fail with AuthRequired (no relay authenticationScope).
            return copilot_remote._send_ahp_cli(remote_target, text)
    return session.route.send(session.id, text, mode)


def whoami() -> Session | None:
    """The calling agent's own session, or None when not run from a Copilot agent's shell.

    The App and the CLI address a session by its runtime id. VS Code's agent host uses an id of
    its own, so there the runtime id has to be found inside a running chat instead.
    """
    runtime_id = os.environ.get(ENV_SESSION_ID)
    if not runtime_id:
        return None
    sessions = find()
    for session in sessions:
        if session.id == runtime_id:
            return session
    for session in sessions:
        running = (session.status or "").startswith("in-progress")
        if (running and isinstance(session.route, _VscodeRoute)
                and runtime_id in session.route.runtime_ids()):
            return session
    raise SendError(f"your Copilot session {runtime_id} is not among the reachable sessions")
