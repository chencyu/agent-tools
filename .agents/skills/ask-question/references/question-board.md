# Question Board

A question board makes each complex question its own conversation: the user reads one question at a time, asks follow-ups and answers, and the agent replies within that question, apart from the others.

## Form

| Harness | Carrier |
| --- | --- |
| Offers an interactive panel, such as a side panel or canvas | A panel whose conversation follows the same model as [assets/question.md](assets/question.md). The fixed mechanism is to be defined; until then, the main agent writes each question's content and specifies the panel, and a subagent on a lightweight model builds it, since building may take many calls and debugging. Once built, the conversation runs between the main agent and the user; the subagent answers nothing. |
| Offers none | Plain Markdown: one file per question, created from [assets/question.md](assets/question.md) |

## Flow (Markdown)

1. Create a board directory where the user can open it from the chat, one file per question, named `NN-<slug>.md` (where the directory lives is to be defined).
2. Fill each file from the template: the question, the background an answer needs (what the agent did and found, with links to the related files), and the options the agent knows with its leaning. Write the background for a user who has not read the earlier conversation.
3. In the chat, list each question's link with a one-line summary, then wait for the user.
4. When the user asks a follow-up or answers in a question's file, append the agent's reply to the end of that file's thread without rewriting earlier messages. When a follow-up changes the question's premise, state the change at the end of the thread rather than editing the question.
5. Once the user confirms an answer, mark the file's header `Status: answered`, and continue the work in the chat on that answer.
