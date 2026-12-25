"""Command line: ``python <skill>/scripts/agentmsg <sdk> list|send``.

    agentmsg copilot list [--name NAME] [--json]
    agentmsg copilot send <session-id> "text" [--mode immediate|enqueue] [--json]
    agentmsg claude  list [--name NAME] [--json]
    agentmsg claude  send <session-id> "text" [--priority now|next|later] [--json]

``claude`` covers the user's sessions on this machine and, through ``claude_remote``, their Remote
Control and cloud sessions. A ``session_...`` id names one of the latter.
``copilot`` covers the user's sessions on this machine and, through ``copilot_remote``, their
online AHP ``remote-cli`` environments and steerable ``remote-app`` sessions.

The SDK is always named by the caller. ``list`` turns a name into an id; ``send`` takes an id and
nothing else, so there is no name-matching in the send path and nothing to guess at when two
sessions share a title.

The sender is never named on the command line. ``send`` finds the calling agent's own session from
its shell's environment and writes the header in ``message.py`` from it; when that fails the
message still goes, with a warning that the recipient cannot reply.
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

# Run as a directory, this file's own folder is sys.path[0] and the package is not importable by
# name until its parent is on the path. That is what lets the tool run with no install.
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from agentmsg import SDKS, claude_remote, claude_sdk, copilot_remote, copilot_sdk  # noqa: E402
from agentmsg.errors import SendError  # noqa: E402
from agentmsg.message import Sender, compose  # noqa: E402


def _identify(from_sdk: str | None = None) -> tuple[Sender | None, str | None]:
    """The calling agent's own session, or None and why it could not be found.

    Raises ``SendError`` when multiple live sessions share this shell and ``from_sdk`` is unset,
    or when an explicit ``from_sdk`` cannot identify the calling session.
    """
    candidates = ((from_sdk, SDKS[from_sdk]),) if from_sdk is not None else SDKS.items()
    found: list[Sender] = []
    problems: list[str] = []
    for name, sdk in candidates:
        try:
            session = sdk.whoami()
        except sdk.SendError as exc:
            problems.append(str(exc))
            continue
        if session is not None:
            remote_id = (getattr(session, "bridge_id", None) if name == claude_sdk.SDK
                         else session.id)
            found.append(Sender(name, session.id, session.name, remote_id))
    if len(found) == 1:
        return found[0], None
    if found:
        choices = ", ".join(f"{s.sdk}: {s.id}" for s in found)
        flags = " or ".join(f"--from-sdk {s.sdk}" for s in found)
        raise SendError(
            f"this shell belongs to more than one agent session ({choices}); "
            f"re-run with {flags}"
        )
    reason = "; ".join(problems) or "not running inside an agent session"
    if from_sdk is not None:
        raise SendError(f"cannot identify caller as {from_sdk}: {reason}")
    return None, reason


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="agentmsg")
    parser.add_argument("sdk", choices=sorted(SDKS), help="which SDK hosts the target")
    sub = parser.add_subparsers(dest="command", required=True)

    listing = sub.add_parser("list", help="live sessions, with their ids")
    listing.add_argument("--name", default=None, help="only sessions with this exact name")
    listing.add_argument("--json", action="store_true")

    sending = sub.add_parser("send", help="send a message to one session id")
    sending.add_argument("session_id")
    sending.add_argument("text", nargs="?", help="message text; omit or '-' to read stdin")
    sending.add_argument("--priority", choices=("now", "next", "later"),
                         help="Claude Code on this machine only. now (default) preempts at the next tool "
                              "boundary; next waits for its own turn; later defers")
    sending.add_argument("--mode", choices=("immediate", "enqueue"), default="immediate",
                         help="Copilot only. immediate (default) is plain Enter: taken at the "
                              "next boundary with anything else pending. enqueue is Ctrl+Enter: "
                              "the runtime hands over exactly one queued item per turn")
    sending.add_argument("--from-sdk", choices=sorted(SDKS), default=None,
                         help="caller's SDK for the reply header; detected automatically, "
                              "override only when multiple agent sessions share this shell")
    sending.add_argument("--json", action="store_true")
    return parser


def _list(sdk, args: argparse.Namespace) -> int:
    sessions = list(sdk.find(args.name))
    if sdk in (claude_sdk, copilot_sdk):
        try:
            sessions += sdk.find_remote(args.name)
        except sdk.SendError as exc:
            print(f"warning: sessions beyond this machine are not listed: {exc}", file=sys.stderr)
    if args.json:
        print(json.dumps([{"id": getattr(s, "session_id", s.id), "name": s.name, "sdk": s.sdk,
                           "host": getattr(s, "host", args.sdk), "status": s.status}
                          for s in sessions], ensure_ascii=False))
        return 0
    for session in sessions:
        print(session.describe())
    if not sessions:
        print("no live sessions", file=sys.stderr)
        return 3
    return 0


def _send_remote_claude(session_id: str, text: str, sender: Sender | None) -> str:
    known = sender or Sender("", "", "")
    is_claude = known.sdk == claude_sdk.SDK
    bridge_id = known.remote_id if is_claude else None
    mode = claude_sdk.permission_class(known.id) if is_claude else None
    return claude_remote.send(session_id, text,
                              claude_remote.RemoteSender(known.name, bridge_id, mode))


def _send(sdk, args: argparse.Namespace) -> int:
    remote_claude = sdk is claude_sdk and sdk.is_remote(args.session_id)
    remote_copilot = sdk is copilot_sdk and sdk.is_remote(args.session_id)
    remote = remote_claude or remote_copilot
    if remote_claude and args.priority:
        raise sdk.SendError("--priority works only for a session on this machine")
    text = sys.stdin.read() if args.text in (None, "-") else args.text
    sender, problem = _identify(args.from_sdk)
    try:
        text = compose(text, sender, remote)
    except ValueError as exc:
        raise sdk.SendError(str(exc)) from exc
    if remote_claude:
        message_id = _send_remote_claude(args.session_id, text, sender)
    elif remote_copilot:
        message_id = copilot_remote.send(args.session_id, text)
    else:
        option = ({"priority": args.priority or "now"} if sdk is claude_sdk
                  else {"mode": args.mode})
        message_id = sdk.send(args.session_id, text, **option)
    if remote_claude and sender and sender.remote_id is None:
        problem = "your session is not connected to Remote Control"
    if problem:
        print(f"warning: {problem}; the recipient cannot reply.", file=sys.stderr)
    if args.json:
        origin = f"{sender.name}@{sender.sdk} {sender.id}" if sender else None
        print(json.dumps({"session_id": args.session_id, "message_id": message_id,
                          "sdk": args.sdk, "from": origin, **option}, ensure_ascii=False))
    else:
        print(f"sent to {args.session_id} (message {message_id})")
    return 0


def main(argv: list[str] | None = None) -> int:
    args = _parser().parse_args(argv)
    sdk = SDKS[args.sdk]
    command = _list if args.command == "list" else _send
    try:
        return command(sdk, args)
    except sdk.SendError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
