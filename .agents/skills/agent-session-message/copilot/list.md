# copilot list

```
python scripts/agentmsg copilot list [--name NAME] [--json]
```

Each line is `<id>  [copilot/<host>] '<name>' <status>`.

## One runtime, three hosts

| host            | Where the session lives                                                       |
| --------------- | ----------------------------------------------------------------------------- |
| `app`           | the desktop app on this machine                                               |
| `cli`           | a standalone CLI on this machine that is running a server                     |
| `vscode`        | a VS Code chat on this machine on the Copilot harness                         |
| `remote-app`    | a desktop app session reachable via GitHub Copilot Mission Control (`/steer`) |
| `remote-cli`    | a Copilot CLI session shared via an online AHP environment (`/remote on`)     |
| `remote-vscode` | a VS Code Agent Host shared as a GitHub Environment (Remote Connections)      |

Every id is a bare UUID (for remote sessions, the SDK session id), and `send` finds the host on its own. An id may appear under one host only: the App's and the CLI's own sessions, which VS Code can also see on disk, are listed under `app` or `cli`, and sessions already reachable locally are omitted from the remote listing.

Remote sessions use the GitHub login Copilot itself stores (`~/.copilot/config.json` `authTokens`, or Copilot CLI's Windows Credential Manager entry). When reading remote sessions fails, local sessions still print and stderr says why.

## Gotchas

- `--name` matches exactly and may return several sessions. Every one is real.
- Absence means unreachable now, not nonexistent.
