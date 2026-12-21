"""Started detached by `__main__` so it outlives the tool call that requested the restart.

Outcome of each run is appended to /tmp/relaunch-session.log as
`<time> <sdk> <session id> <result> <typed line>`. A failed trust grant adds a line whose result
is TrustFailed and whose last field is the error. The one argument is the JSON payload of `__main__`.
"""

import json
import math
import os
import re
import shlex
import signal
import subprocess
import sys
import time
from datetime import datetime
from pathlib import Path

from .proc import device_of, is_alive, read_stat, tty_device
from .sdk import Payload, Sdk, load_sdk

# Not tempfile.gettempdir(): copilot points each process's TMPDIR at a directory of its own
# (/tmp/copilot-<uuid>), so the resumed session, a new process, would look for the log and the
# prompt file somewhere else.
TEMP_DIR = Path('/tmp')
LOG = TEMP_DIR / 'relaunch-session.log'
FORCE_EXIT_WAIT = 15
SHELL_READY_TIMEOUT = 30
POLL = 0.1
# The pane route waits for states it observes, never for a time; these bounds only end a wait
# that would otherwise never end.
EXIT_ATTEMPTS = 3
INPUT_SHOWN_TIMEOUT = 5
EXIT_WAIT = 10
# Clears the input box from its end, line by line, whatever it holds: the user's draft, typed-ahead
# text, or a prompt put back by a cancelled turn. On an empty box each key does nothing, and none of
# them cancels a turn, arms an exit or answers a dialog.
CLEAR_INPUT_KEYS = ['C-u', 'BSpace'] * 200


def log(sdk: Sdk, session_id: str, result: str, line: str = '') -> None:
    with LOG.open('a', encoding='utf-8') as file:
        file.write(f'{datetime.now().astimezone().isoformat()} {sdk.name} {session_id} {result} {line}\n')


def wait_until_gone(pid: int, seconds: float) -> bool:
    deadline = time.monotonic() + seconds
    while is_alive(pid):
        if time.monotonic() >= deadline:
            return False
        time.sleep(POLL)
    return True


def exit_agent(sdk: Sdk, pid: int) -> bool:
    """Outside tmux, interrupts the agent until it exits: each SIGINT advances it one step toward
    exit (cancel the turn, clear input, confirm), so presses repeat, one interval apart."""
    for _ in range(sdk.interrupt_presses):
        try:
            os.kill(pid, signal.SIGINT)
        except ProcessLookupError:
            return True
        if wait_until_gone(pid, sdk.interrupt_interval):
            return True
    return wait_until_gone(pid, FORCE_EXIT_WAIT)


def tmux(*args: str) -> subprocess.CompletedProcess[str]:
    # tmux writes UTF-8; the detached worker's locale may not be, and the prompt glyph must survive decoding.
    return subprocess.run(['tmux', *args], capture_output=True, encoding='utf-8', errors='replace')


def pane_holds_shell(pane: str, shell_pid: int) -> bool:
    """The pane must still be the launching shell's terminal before any key goes to it."""
    pane_tty = tmux('display-message', '-p', '-t', pane, '#{pane_tty}').stdout.strip()
    shell = read_stat(shell_pid)
    try:
        return bool(pane_tty) and shell is not None and device_of(pane_tty) == tty_device(shell.tty_nr)
    except OSError:
        return False


def wait_for_pane_text(pane: str, pattern: str, seconds: float) -> bool:
    deadline = time.monotonic() + seconds
    while True:
        if re.search(pattern, tmux('capture-pane', '-p', '-t', pane).stdout, re.MULTILINE):
            return True
        if time.monotonic() >= deadline:
            return False
        time.sleep(POLL)


def exit_through_pane(sdk: Sdk, pid: int, pane: str) -> str:
    """Types the agent's own exit command; returns '' once the agent is gone, else the result."""
    shown = re.escape(sdk.input_prompt) + r'\s*' + re.escape(sdk.exit_command) + r'(\s|$)'
    for _ in range(EXIT_ATTEMPTS):
        if not is_alive(pid):
            return ''
        tmux('send-keys', '-t', pane, *CLEAR_INPUT_KEYS)
        tmux('send-keys', '-t', pane, '-l', sdk.exit_command)
        # Enter is pressed only on the command in the input box: in a menu or a question it would
        # confirm whatever is highlighted.
        if not wait_for_pane_text(pane, shown, INPUT_SHOWN_TIMEOUT):
            continue
        tmux('send-keys', '-t', pane, 'Enter')
        if wait_until_gone(pid, EXIT_WAIT):
            return ''
        if sdk.exit_blocked_pattern and wait_for_pane_text(pane, re.escape(sdk.exit_blocked_pattern), 0):
            # Its own dialog asks what to do with the work still running; the answer is the agent's.
            tmux('send-keys', '-t', pane, 'Escape')
            return 'BackgroundWork'
    if not is_alive(pid):
        return ''
    tmux('send-keys', '-t', pane, *CLEAR_INPUT_KEYS)
    return 'StillRunning'


def shell_is_reading(shell_pid: int) -> bool:
    """A shell at its prompt owns its terminal's foreground; keys typed earlier, while the agent
    still held it, would reach the agent instead. It must stay there for a few polls in a row."""
    deadline = time.monotonic() + SHELL_READY_TIMEOUT
    steady = 0
    while time.monotonic() < deadline:
        stat = read_stat(shell_pid)
        if stat is None or stat.state in ('Z', 'X'):
            return False
        steady = steady + 1 if stat.pgrp == stat.tpgid else 0
        if steady >= 3:
            return True
        time.sleep(POLL)
    return False


def relaunch_line(sdk: Sdk, resume_args: list[str], prompt_file: str | None, delay: float) -> str:
    args = ' '.join(shlex.quote(arg) for arg in resume_args)
    prompt = ''
    if prompt_file:
        # The shell reads the prompt from the file and deletes the file while evaluating this
        # argument, before anything it is passed to runs; the text becomes the agent's first prompt.
        path = shlex.quote(prompt_file)
        prompt = sdk.prompt_words(f'"$(cat -- {path}; rm -f -- {path})"')
    program = shlex.quote(sdk.command())
    if not delay:
        return f'command {program} {args}{prompt}'
    # The shell itself waits, so the delay shows on screen and Ctrl+C there cancels the relaunch.
    # The prompt is an argument of the wait, so the file is gone even if the wait is cancelled.
    announce = f'echo "{os.path.basename(sdk.command())} relaunches at $(date -d "+{math.ceil(delay)} seconds" "+%Y-%m-%d %H:%M:%S")"'
    script = f'{announce}; sleep {delay:g}; exec "$@"'
    return f'sh -c {shlex.quote(script)} sh {program} {args}{prompt}'


def type_into_pane(pane: str, line: str) -> bool:
    typed = subprocess.run(['tmux', 'send-keys', '-t', pane, '-l', line], capture_output=True)
    return typed.returncode == 0 and subprocess.run(['tmux', 'send-keys', '-t', pane, 'Enter'], capture_output=True).returncode == 0


def main(payload: Payload) -> None:
    sdk = load_sdk(payload.sdk)
    session_id = payload.session_id
    prompt_file = payload.prompt_file
    line = '' if payload.exit_only else relaunch_line(sdk, list(payload.resume_args), prompt_file, payload.delay)
    # An exit during the requesting tool call would record it as interrupted, so the exit waits
    # for that call's process to end; the margin covers the agent recording the result after the exit.
    wait_until_gone(payload.tool_call_pid, float('inf'))
    time.sleep(0.5)
    if payload.pane and not pane_holds_shell(payload.pane, payload.shell_pid):
        exit_failure = 'PaneMismatch'
    elif payload.pane:
        exit_failure = exit_through_pane(sdk, payload.agent_pid, payload.pane)
    else:
        exit_failure = '' if exit_agent(sdk, payload.agent_pid) else 'StillRunning'
    if exit_failure:
        result = exit_failure
    elif payload.exit_only:
        result = 'Exited'
    else:
        grant_trust(sdk, session_id, list(payload.trust))
        if not shell_is_reading(payload.shell_pid):
            result = 'ShellNotReading'
        elif not pane_holds_shell(payload.pane, payload.shell_pid):
            result = 'PaneMismatch'
        else:
            result = 'Relaunched' if type_into_pane(payload.pane, line) else 'InputFailed'
    # Only a typed relaunch line consumes the prompt file; on every other outcome nothing will read it.
    if prompt_file and result != 'Relaunched':
        Path(prompt_file).unlink(missing_ok=True)
    log(sdk, session_id, result, line)


def grant_trust(sdk: Sdk, session_id: str, items: list[str]) -> None:
    # A grant that fails still lets the relaunch run; the agent then asks for that trust itself.
    if not items:
        return
    try:
        sdk.grant_trust(items)
    except Exception as error:
        log(sdk, session_id, 'TrustFailed', str(error))


if __name__ == '__main__':
    main(Payload(**json.loads(sys.argv[1])))
