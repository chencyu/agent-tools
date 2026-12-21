#!/usr/bin/env python3
"""Run from an agent's tool shell to restart that session with its launch args.

    relaunch <sdk> [--exit-only] [--prompt TEXT] [--delay SECONDS] [--result] [-- EXTRA_ARGS...]

<sdk> names the agent (claude or copilot); it is never detected. Returns at once; once the tool
call running this script has finished, the agent exits gracefully and the same command, resuming
this session, is typed into the tmux pane that launched it. EXTRA_ARGS are options appended to
the launch args; the agent's own parser resolves any repeats. --prompt becomes the resumed
session's first user message. --delay makes the shell wait that long between the exit and the
relaunch. --exit-only stops after the graceful exit. --result reports what the last restart of
this session did.
"""

import argparse
import json
import os
import shutil
import subprocess
import sys
from dataclasses import asdict, replace
from pathlib import Path

# Run as a directory, this file's own folder is sys.path[0] and the package is not importable by
# name until its parent is on the path.
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from relaunch.launch_args import arg_groups, assert_extra_args, kept_launch_args  # noqa: E402
from relaunch.proc import device_of, read_argv, read_comm, read_stat, tty_device  # noqa: E402
from relaunch.sdk import ArgGroup, Payload, RestartError, Sdk, load_sdk  # noqa: E402
from relaunch.worker import LOG, TEMP_DIR  # noqa: E402

# Shells whose command syntax the typed relaunch line is written in.
POSIX_SHELLS = frozenset({'bash', 'zsh', 'sh', 'dash', 'ksh', 'ash'})


def parse_command_line(argv: list[str]) -> tuple[argparse.Namespace, list[str]]:
    own, extra = (argv[:argv.index('--')], argv[argv.index('--') + 1:]) if '--' in argv else (argv, [])
    parser = argparse.ArgumentParser(prog='relaunch', description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument('sdk', choices=['claude', 'copilot'])
    parser.add_argument('--exit-only', action='store_true')
    parser.add_argument('--prompt')
    parser.add_argument('--delay', type=float, default=0)
    parser.add_argument('--result', action='store_true', help='report what the last restart of this session did')
    options = parser.parse_args(own)
    if options.delay < 0:
        parser.error('--delay must not be negative')
    if options.result and (extra or options.exit_only or options.prompt or options.delay):
        parser.error('--result only reports; it cannot be combined with other options.')
    if options.exit_only and (extra or options.prompt or options.delay):
        parser.error('extra args, --prompt, and --delay shape the relaunch; they cannot be combined with --exit-only.')
    return options, extra


def tool_call_pid(agent_pid: int) -> int:
    """The process the agent spawned for this tool call: this process's ancestor whose parent is the agent."""
    pid = os.getpid()
    while True:
        stat = read_stat(pid)
        if stat is None or stat.ppid <= 1:
            raise RestartError(f'This shell does not descend from the agent (PID {agent_pid}); run it from an agent tool call.')
        if stat.ppid == agent_pid:
            return pid
        pid = stat.ppid


def tmux_pane_for(shell_pid: int, label: str) -> str:
    """The tmux pane the launching shell runs in; the relaunch line can only be typed through it."""
    pane = os.environ.get('TMUX_PANE')
    if not pane or not shutil.which('tmux'):
        raise RestartError(f'{label} is not running inside tmux, the only way to type a relaunch line into its shell; restarting would only exit it.')
    result = subprocess.run(['tmux', 'display-message', '-p', '-t', pane, '#{pane_tty}'], capture_output=True, text=True)
    pane_tty = result.stdout.strip()
    shell = read_stat(shell_pid)
    if result.returncode or not pane_tty or shell is None or device_of(pane_tty) != tty_device(shell.tty_nr):
        raise RestartError(f'The shell that launched {label} is not in tmux pane {pane}; restarting would only exit it.')
    if read_comm(shell_pid) not in POSIX_SHELLS:
        raise RestartError(f'{label} was launched by {read_comm(shell_pid)}, not a POSIX shell; restarting would only exit it.')
    return pane


def write_prompt_file(sdk: Sdk, session_id: str, prompt: str) -> str:
    # Kept in a file so the typed line stays short: newlines, quotes, and non-ASCII text in the
    # prompt cannot be typed as keystrokes reliably.
    path = TEMP_DIR / f'{sdk.name}-restart-{session_id}.prompt'
    descriptor = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(descriptor, 'w', encoding='utf-8') as file:
        file.write(prompt)
    return str(path)


def report_notices(sdk: Sdk, kept_groups: list[ArgGroup], extra_groups: list[ArgGroup], trust: list[str]) -> None:
    """Consequences of the extra args that the caller could not know before the call."""
    kept_names = {name for group in kept_groups for name in group.names}
    for group in extra_groups:
        repeated = [name for name in group.names if name in kept_names]
        if repeated:
            print(f"Note: {', '.join(repeated)} was already launched; {sdk.label} resolves the repeat "
                  '(a single-value option takes the later value, a repeatable one keeps both).')
    if extra_groups and not sdk.extra_args_checked:
        print(f'Note: {sdk.label} cannot check the extra args before exiting; if it refuses them the relaunch '
              'fails in the shell after the exit, while the log still reads Relaunched.')
    if trust:
        print(f"Note: after the exit these are trusted permanently so {sdk.label} starts without asking: {', '.join(sdk.trust_targets(trust))}")


LOG_RESULTS = {
    'Relaunched': 'The relaunch line was typed into the shell.',
    'Exited': 'The agent exited; nothing was relaunched, as requested.',
    'StillRunning': 'The agent did not exit; no relaunch line was typed. Tell the user.',
    'BackgroundWork': 'The agent would not exit while its background work ran, so it was left running; nothing was relaunched. Stop that work, then restart again.',
    'PaneMismatch': "The tmux pane was no longer the launching shell's own; no key was sent. Tell the user.",
    'ShellNotReading': 'The agent exited but its shell never returned to a prompt; nothing was typed. Tell the user.',
    'InputFailed': 'The agent exited but typing the relaunch line failed. Tell the user to relaunch by hand.',
}


def report_result(sdk: Sdk) -> None:
    """What the last restart of this session did, from the log the worker writes."""
    session_id = sdk.session_id()
    if not session_id:
        raise RestartError(f"No {sdk.label} session id in this shell's environment; run it from a {sdk.label} tool call.")
    entries = [line.split(' ', 4) for line in (LOG.read_text(encoding='utf-8').splitlines() if LOG.exists() else [])]
    mine = [entry for entry in entries if len(entry) >= 4 and entry[1] == sdk.name and entry[2] == session_id]
    outcomes = [entry for entry in mine if entry[3] != 'TrustFailed']
    if not outcomes:
        print('No restart is recorded for this session.')
        return
    time_stamp, _, _, result, *typed = outcomes[-1]
    print(f'{time_stamp} {result}: {LOG_RESULTS.get(result, "unknown result")}')
    if result == 'Relaunched' and (TEMP_DIR / f'{sdk.name}-restart-{session_id}.prompt').exists():
        print('The prompt file still exists, so the typed line never ran.')
    for entry in mine:
        if entry[3] == 'TrustFailed':
            print(f'Trust could not be granted ({entry[4] if len(entry) > 4 else "no detail"}); the agent asks for it itself.')
    if typed and typed[0]:
        print(f'Typed line: {typed[0]}')


def main() -> None:
    options, extra_args = parse_command_line(sys.argv[1:])
    sdk = load_sdk(options.sdk)
    if options.result:
        report_result(sdk)
        return
    agent_pid, session_id = sdk.agent_pid(), sdk.session_id()
    agent_stat = read_stat(agent_pid) if agent_pid else None
    if not agent_pid or not session_id or agent_stat is None:
        raise RestartError(f"No {sdk.label} process or session id in this shell's environment; run it from a {sdk.label} tool call.")
    shell_pid = agent_stat.ppid
    payload = Payload(sdk.name, agent_pid, shell_pid, session_id, tool_call_pid(agent_pid), options.exit_only)
    if options.exit_only:
        # In a pane the exit is typed as the agent's exit command; outside tmux it interrupts.
        try:
            payload = replace(payload, pane=tmux_pane_for(shell_pid, sdk.label))
        except RestartError:
            pass
    else:
        pane = tmux_pane_for(shell_pid, sdk.label)
        # Built here, while the agent runs: its command line is readable only then, and a rejected
        # extra arg must fail this call rather than leave the agent exited.
        argv = read_argv(agent_pid)
        exe = sdk.executable(argv[0])
        table = sdk.option_table(exe)
        extra_groups = list(arg_groups(extra_args, sdk, table, exe))
        assert_extra_args(extra_groups, sdk)
        kept = kept_launch_args(argv[1:], sdk, table, exe)
        resume_args = [*kept, *extra_args, '--resume', session_id]
        sdk.test_resume_args(exe, resume_args)
        # Trust the agent would ask for at startup because of the relaunch args. Found and checked
        # here so a bad extra value fails this call; granted by the worker after the exit, so the
        # exiting agent cannot overwrite it with the state it holds in memory.
        trust = sdk.relaunch_trust(list(arg_groups(kept, sdk, table, exe)), extra_groups)
        report_notices(sdk, list(arg_groups(kept, sdk, table, exe)), extra_groups, trust)
        prompt_file = write_prompt_file(sdk, session_id, options.prompt) if options.prompt else ''
        payload = replace(payload, pane=pane, resume_args=tuple(resume_args), trust=tuple(trust),
                          prompt_file=prompt_file, delay=options.delay)
    package = Path(__file__).resolve().parent
    subprocess.Popen(
        [sys.executable, '-m', 'relaunch.worker', json.dumps(asdict(payload))], cwd=package.parent,
        stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, start_new_session=True)


if __name__ == '__main__':
    try:
        main()
    except RestartError as error:
        sys.exit(f'relaunch: {error}')
