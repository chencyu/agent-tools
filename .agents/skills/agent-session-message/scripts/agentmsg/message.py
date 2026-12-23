"""The one wire format every message sent through this tool carries, whichever SDK delivers it.

    from: <session-name>
    at: <host>
    sdk: <claude|copilot>
    reply: skill:agent-session-message: `agentmsg <sdk> send <session-id> "<message>"`
    ---
    <text>

Each field sits on its own line so session names containing ``/``, ``@``, spaces, or punctuation
cannot be confused with delimiters.

agentmsg builds the header from the sender's own session, so an agent never types its own name or
id. No recipient runtime attributes a message for us: Claude Code shows a raw-pipe message as
coming from an anonymous peer, and the Copilot runtime as a plain user turn. The header is the
only attribution that survives both, and naming the skill keeps the same format whether the
recipient runs on this machine or another.

Remote messages from Claude Code also append ``, or SendMessage to bridge:<remote-id>`` as a
fallback for recipients without this skill.

A sender that cannot be identified still gets its message through, marked as not answerable:

    from: unknown
    reply: not possible; the sender could not be identified.
    ---
    <text>
"""

from __future__ import annotations

import socket
from dataclasses import dataclass, field


@dataclass(frozen=True)
class Sender:
    sdk: str
    id: str
    name: str
    #: Where the sender is reachable from another machine; None when it is not.
    remote_id: str | None = None
    #: Hostname of the machine sending the message.
    host: str = field(default_factory=socket.gethostname)


def _reply_line(sender: Sender, remote: bool) -> str:
    target_id = sender.remote_id if remote else sender.id
    if target_id is None:
        return "reply: not possible; the sender is not reachable from another machine."
    line = (f'reply: skill:agent-session-message: '
            f'`agentmsg {sender.sdk} send {target_id} "<message>"`')
    if remote and sender.sdk == "claude":
        line += f", or SendMessage to bridge:{target_id}"
    return line


def compose(text: str, sender: Sender | None, remote: bool = False) -> str:
    if not text.strip():
        raise ValueError("refusing to send an empty message")
    if sender is None:
        header = ["from: unknown",
                  "reply: not possible; the sender could not be identified."]
    else:
        header = [f"from: {sender.name or 'unnamed'}",
                  f"at: {sender.host}",
                  f"sdk: {sender.sdk}",
                  _reply_line(sender, remote)]
    return "\n".join([*header, "---", text])
