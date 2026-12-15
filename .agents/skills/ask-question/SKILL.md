---
name: ask-question
description: Must load before asking user questions. Do not use harness `ask_question` directly without this skill.
---

# Ask Question

How to ask a question depends on how much beyond the question itself the user needs in order to answer it.

| Kind | Test | How to ask |
| --- | --- | --- |
| Simple | The question carries enough information on its own, or common sense settles it; the user answers without retracing earlier work or looking anything up | Ask in the chat with `ask_question` |
| Complex | The question cannot hold everything needed; the user must first learn what the agent did, found, tried or ran into, or must look into related documents, before they can answer | Build a [question board](references/question-board.md) |

In a batch, each complex question goes to the question board; the simple ones are still asked in the chat with `ask_question`.

A complex question never goes into the `ask_question` form: the form holds one line of question and options, has no room for the background an answer needs, and allows no follow-up per question.
