# claude list

```
python scripts/agentmsg claude list [--name NAME] [--json]
```

A session on this machine prints as `<id>  [claude] '<name>' <status> pid=<pid>`.

The user's active sessions elsewhere follow, as `session_<id>  [claude] '<name>' <status> <host>`:

| `<host>`         | The session runs                                               |
| ---------------- | -------------------------------------------------------------- |
| `remote-control` | on another machine; `offline` when its connection has dropped  |
| `cloud`          | in Claude Code on the web                                      |

They are read from Claude's servers with the claude.ai login Claude Code stores on this machine. When that fails, the local sessions still print and stderr says why.

## Gotchas

- Of the sessions on this machine, only those whose inbox token is readable or that are on Remote Control appear. A running session can be omitted, so absence means unreachable now, not nonexistent.
- The runtime renames a session that claims a name already held by a live one, appending a suffix. A name you did not choose, such as `<base>-d4`, is therefore a collision survivor and may belong to unrelated work — confirm what a session is before messaging it.
- `--name` matches exactly and may return several sessions.
