# copilot send

```
python scripts/agentmsg copilot send <id> "text" [--mode immediate|enqueue] [--json]
```

The sender header is added for you; see the skill's main page.

Text may be `-` to read stdin, which is how anything long or multi-line should be passed.

## Remote sessions use each host's working transport

- **`remote-cli`** (Copilot CLI 1.0.110+, shared with `/remote on`) and **`remote-vscode`** (VS Code shared as a GitHub Environment via Remote Connections): connect directly over **AHP 1.1 / Azure Web PubSub** (`GET /environments/<id>/connect`), authenticate with RFC 9180 HPKE (`cryptography` from the skill's `.venv`), and dispatch `chat/pendingMessageSet` (`kind: "queued"`, `origin.kind: "user"`). Legacy Mission Control `/steer` was removed in CLI 1.0.110 (`github/copilot-cli#5528`) and forks VS Code's local Chat UI, so neither uses `/steer`.
- Once a VS Code session is shared as a GitHub Environment, `send` routes through its AHP-over-AWPS relay even from the same machine: VS Code requires a relay `authenticationScope` credential sponsor after a session has received any remote AHP turn. App and CLI are unaffected and keep using local IPC.
- **`remote-app`** (Copilot App): posts `{"type":"user_message","content":...}` to `POST /tasks/<task-id>/steer` with `Idempotency-Key`, delivering directly into the open desktop App window.
- `--mode` applies only to sessions on this machine.
- After an error saying the message may have arrived, ask the user to check the recipient before sending it again.

## Mode decides when the message is read

`--mode` is the input box's own choice (for sessions on this machine), and the default is what plain Enter does.

| mode                  | Input box  | Delivery                                                                          |
| --------------------- | ---------- | --------------------------------------------------------------------------------- |
| `immediate` (default) | Enter      | taken at the target's next boundary, together with everything else pending for it |
| `enqueue`             | Ctrl+Enter | waits, and the runtime then hands the agent exactly one queued item per turn      |

Measured on a live session: three messages sent with `enqueue` produced one delivery and left two waiting, while a burst sent with `immediate` arrived together in one turn. So `enqueue` turns a burst into a backlog that drains slower than it fills.

Keep the default. Choose `enqueue` only when the message is genuinely lower priority than whatever the target is doing, and never for several messages in a row.
