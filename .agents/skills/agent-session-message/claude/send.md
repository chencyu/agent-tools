# claude send

```
python scripts/agentmsg claude send <id> "text" [--priority now|next|later] [--json]
```

The sender header is added for you; see the skill's main page.

Text may be `-` to read stdin, which is how anything long or multi-line should be passed.

## A `session_...` id goes through Claude's servers

The message leaves this machine and reaches the session as a peer message. It carries your session's name, Remote Control address and permission mode, the mode being the one your transcript last recorded.

- `sent` means the servers accepted it. The recipient may still hold or refuse it, and nothing reports back. By default it holds a message when one side bypasses permission prompts and the other does not.
- An `offline` session receives it once its machine reconnects.
- A cloud session receives it but cannot reply.
- After an error saying the message may have arrived, ask the user to check the recipient before sending it again.
- The login is only read. When it is missing or expired, the error says so, and the user renews it by opening Claude Code.
- With `isolatePeerMachines` set, `send` refuses, because each such message needs the user's approval.

## Priority decides when the message is read

It applies to sessions on this machine; a `session_...` id takes no `--priority`.

| priority        | Delivery                                                |
| --------------- | ------------------------------------------------------- |
| `now` (default) | preempts at the recipient's next tool boundary          |
| `next`          | arrives as its own user turn after the current one ends |
| `later`         | defers                                                  |

`now` waits for a tool boundary; it does not interrupt mid-inference.
