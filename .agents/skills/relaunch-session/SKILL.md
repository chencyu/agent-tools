---
name: relaunch-session
description: Must load before exiting or restarting the running agent session. Do not exit or restart this session without this skill.
compatibility: Claude Code or Copilot CLI launched from an interactive PowerShell prompt on Windows (a terminal window, or a tmux/psmux pane), or from an interactive POSIX shell inside tmux on Linux (Python 3.10+).
---

# Relaunch Session

A restart exits the agent gracefully, then has the launching shell run the launch again with `--resume <this session>`. The script starts a detached worker that does both once the tool call running the script has finished.

`<sdk>` is `claude` or `copilot`, always named by the caller and never detected.

## Run

Windows: `& "scripts\restart.ps1" <sdk> [options]`. Linux: `python3 scripts/relaunch <sdk> [options] [-- <extra args>]`. Options are given Windows form / Linux form. `--help` / `Get-Help` lists them all.

- Restart: no options.
- Restart and keep working: `-Prompt '<text>'` / `--prompt '<text>'`. The text arrives as the resumed session's first user message, so the agent continues without the user; the resumed agent sees the full history but takes this message as its turn's instruction, so name the concrete next step.
- Restart with added options: `-ExtraArgs '<option>', '<value>', ...` / `-- <option> <value> ...`. They follow the kept launch args and only add; an original arg cannot be removed. Pass nothing but options, each with its values.
- Relaunch later: `-DelaySeconds <n>` / `--delay <n>`. The launching shell waits between the exit and the relaunch, shows the user the relaunch time, and cancels the relaunch if the user presses Ctrl+C during the wait.
- Exit without relaunch: `-ExitOnly` / `--exit-only`

## Steps

1. Take stock of what is still running in this session (subagents, background shells, scheduled tasks, and the like) and record, for each, how far it got and what must be redone after the restart. The exit kills them without warning, and this record is all that survives. Put it in the prompt when relaunching, or tell the user for an exit without relaunch.
2. Stop them gracefully.
3. Say everything to the user: the exit follows the restart call's return and cuts off whatever comes after.
4. Run the restart as the last tool call of the turn. It prints notes about what the extra args will do; relay any that matter to the user. If it refuses, report why; exiting anyway would leave nothing to relaunch.

## After resuming

Run the restart script with `<sdk>` and `-Result` / `--result`: it reports what the restart did and whether the typed line ran.
