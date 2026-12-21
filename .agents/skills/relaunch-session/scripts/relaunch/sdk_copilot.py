"""GitHub Copilot CLI specifics."""

import fcntl
import json
import os
import re
import shutil
import subprocess
import time
from collections.abc import Sequence
from pathlib import Path

from .proc import nearest_ancestor, read_argv
from .sdk import ArgGroup, Kind, Option, RestartError, Sdk, git_output, values_of

OPTION_LINE = re.compile(
    r'^ {2}(?:(?P<short>-\w)(?:, )?)? *(?P<long>--[\w-]+)?(?P<inline>\[=.*)?(?P<value> \[?<[^>]*>(?P<many>\.\.\.)?\]?)?$')


class CopilotSdk(Sdk):
    name = 'copilot'
    label = 'Copilot CLI'
    # Outside tmux each interrupt takes one step: cancel the turn, clear the input, arm the exit
    # confirmation, then quit. The requesting turn is usually still running when the presses start.
    # In a pane copilot runs /exit at once, also mid-turn, and exits with background tasks running.
    interrupt_presses = 5
    interrupt_interval = 0.5
    # Options that choose or seed the conversation; a restart replaces them with --resume <this session>.
    # The hidden --worktree, --cloud, and --new-session-id start a new session and clap refuses them with --resume.
    session_selectors = frozenset({
        '--resume', '--continue', '--session-id', '--connect', '--name', '--interactive', '--prompt',
        '--fleet', '--attachment', '--worktree', '--cloud', '--new-session-id'})
    # Options that end the launch or start no TUI.
    extra_arg_rejects = frozenset({
        '--acp', '--help', '--version', '--server', '--headless', '--managed-server', '--stdio',
        '--embedded-host', '--print-debug-info', '--collect-debug-logs'})
    # A copilot that started interactively had no subcommand, and clap rejects option values that
    # start with '-', so every word after an option missing from the table belongs to it.
    unknown_option_kind: Kind = 'variadic'

    def _program(self) -> str:
        return os.environ.get('COPILOT_CLI_PATH') or 'copilot'

    def agent_pid(self) -> int | None:
        # COPILOT_LOADER_PID is inherited by a copilot started from another copilot's shell, so it can
        # name the outer one; the nearest copilot ancestor of this shell is the agent that owns it.
        program = os.path.basename(self._program())
        return nearest_ancestor(os.getpid(), lambda pid: bool(read_argv(pid)) and os.path.basename(read_argv(pid)[0]) == program)

    def session_id(self) -> str | None:
        return os.environ.get('COPILOT_AGENT_SESSION_ID')

    def command(self) -> str:
        return self._program()

    def executable(self, argv0: str) -> str:
        return shutil.which(self._program()) or shutil.which(argv0) or argv0

    def option_table(self, exe: str) -> dict[str, Option]:
        table: dict[str, Option] = {}
        for line in subprocess.run([exe, '--help'], capture_output=True, text=True).stdout.splitlines():
            match = OPTION_LINE.match(line)
            if not match or not (match['short'] or match['long']):
                continue
            if match['inline']:
                kind: Kind = 'optional'
            elif not match['value']:
                kind = 'none'
            elif match['many']:
                kind = 'variadic'
            elif match['value'].startswith(' ['):
                kind = 'optional'
            else:
                kind = 'required'
            option = Option(match['long'] or match['short'], kind)
            for spelling in (match['short'], match['long']):
                if spelling:
                    table[spelling] = option
        # --help omits hidden options. These spellings must resolve to their canonical names for the
        # selector checks: -w is --worktree and --effort is --reasoning-effort in clap's own errors.
        worktree = Option('--worktree', 'optional')
        for spelling in ('-w', '--worktree'):
            table.setdefault(spelling, worktree)
        if '--effort' not in table and '--reasoning-effort' in table:
            table['--effort'] = table['--reasoning-effort']
        return table

    def test_resume_args(self, exe: str, resume_args: Sequence[str]) -> None:
        # clap validates conflicts and enum values before acting on --version, so this dry run rejects a
        # relaunch that would fail (e.g. --mode over an original --autopilot) while the agent still runs.
        result = subprocess.run([exe, *resume_args, '--version'], capture_output=True, text=True)
        if result.returncode:
            raise RestartError(f'copilot rejects the relaunch args: {(result.stdout + result.stderr).strip()}')

    def prompt_words(self, expression: str) -> str:
        # copilot's positionals are subcommands; an interactive session's initial prompt is -i.
        return f' -i {expression}'

    # copilot asks at startup to trust its working directory unless that directory, an ancestor, or its
    # git root is in `trustedFolders` of config.json. With --resume the working directory is the last
    # -C, else the session's stored cwd. A "Yes" at the prompt holds only for that run, so the
    # relaunch needs the entry too. The config directory is the last --config-dir, else COPILOT_HOME,
    # else ~/.copilot.
    def _home(self, groups: Sequence[ArgGroup]) -> Path:
        config_dirs = values_of(groups, '--config-dir')
        return Path(config_dirs[-1] if config_dirs else os.environ.get('COPILOT_HOME') or Path.home() / '.copilot')

    def relaunch_trust(self, kept: Sequence[ArgGroup], extra: Sequence[ArgGroup]) -> list[str]:
        # A relative -C resolves against the launching shell's directory, which this tool shell
        # cannot see: an extra one is refused, a kept one is left to ask.
        for directory in values_of(extra, '-C'):
            if not os.path.isabs(directory):
                raise RestartError(f"extra args: give -C an absolute path, not '{directory}'.")
            if not os.path.isdir(directory):
                raise RestartError(f"extra args: -C '{directory}' is not an existing directory.")
        groups = [*kept, *extra]
        home = self._home(groups)
        directories = values_of(groups, '-C')
        directory = directories[-1] if directories else self._stored_cwd(home)
        if not directory or not os.path.isabs(directory) or not os.path.isdir(directory):
            return []
        directory = os.path.normpath(directory)
        config = home / 'config.json'
        try:
            trusted = trusted_folders(config.read_text())
        except (OSError, ValueError):
            trusted = []
        return [] if folder_trusted(directory, trusted) else [str(config), directory]

    def _stored_cwd(self, home: Path) -> str | None:
        try:
            workspace = (home / 'session-state' / (self.session_id() or '') / 'workspace.yaml').read_text()
        except OSError:
            return None
        match = re.search(r'^cwd: (.+)$', workspace, re.MULTILINE)
        return match[1].strip() if match else None

    def trust_targets(self, items: Sequence[str]) -> list[str]:
        # The first item is the config file the grant edits; the rest are the folders.
        return list(items[1:])

    def grant_trust(self, items: Sequence[str]) -> None:
        """Runs after copilot has exited, under its trusted-folders lock and every other
        config.json lock present, so no copilot writes config.json meanwhile. The entry is inserted
        into the text rather than the file re-serialized, which keeps the comments and every other byte."""
        config_path, *directories = items
        config = Path(config_path)
        lock_paths = {config.with_name(config.name + '.trusted-folders.lock'), *config.parent.glob(config.name + '.*.lock')}
        handles = []
        try:
            for lock_path in sorted(lock_paths):
                handle = open(lock_path, 'a')
                handles.append(handle)
                lock_exclusive(handle, lock_path)
            original = config.read_text() if config.exists() else '{}\n'
            text = original
            for directory in directories:
                # Checked again under the lock, since another copilot may have added a covering folder since.
                if not folder_trusted(directory, trusted_folders(text), use_git_root=False):
                    text = add_trusted_folder(text, directory)
            if text == original:
                return
            only_trusted_changed(original, text)
            temp = config.with_name(f'{config.name}.{os.getpid()}.tmp')
            temp.write_text(text, encoding='utf-8')
            if config.exists():
                shutil.copymode(config, temp)
            os.replace(temp, config)
        finally:
            for handle in handles:
                handle.close()


def lock_exclusive(handle, lock_path: Path) -> None:
    deadline = time.monotonic() + 10
    while True:
        try:
            fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
            return
        except OSError:
            if time.monotonic() > deadline:
                raise RestartError(f'{lock_path} stayed locked.')
            time.sleep(0.1)


def parse_config(text: str) -> dict[str, object]:
    """config.json starts with // comment lines and may carry trailing commas; JSON readers must be told to skip both."""
    without_comments = re.sub(r'^\s*//.*$', '', text, flags=re.MULTILINE)
    without_trailing_commas = re.sub(r',(\s*[\]}])', r'\1', without_comments)
    parsed = json.loads(without_trailing_commas) if without_trailing_commas.strip() else {}
    if not isinstance(parsed, dict):
        raise ValueError('config.json root is not an object')
    return parsed


def trusted_folders(text: str) -> list[str]:
    folders = parse_config(text).get('trustedFolders', [])
    return [folder for folder in folders if isinstance(folder, str)] if isinstance(folders, list) else []


def folder_trusted(directory: str, trusted: Sequence[str], use_git_root: bool = True) -> bool:
    covering = {directory}
    parent = os.path.dirname(directory)
    while parent not in covering:
        covering.add(parent)
        parent = os.path.dirname(parent)
    root = git_output(directory, 'rev-parse', '--show-toplevel') if use_git_root and shutil.which('git') else None
    if root:
        covering.add(os.path.normpath(root))
    return any(os.path.normpath(folder) in covering for folder in trusted)


def only_trusted_changed(original: str, updated: str) -> None:
    """The result must still parse and must differ from the original only in trustedFolders."""
    try:
        before, after = parse_config(original), parse_config(updated)
    except ValueError as error:
        raise RestartError(f'config.json does not parse: {error}')
    before.pop('trustedFolders', None)
    after.pop('trustedFolders', None)
    if before != after:
        raise RestartError('Inserting into trustedFolders would change other settings.')


def add_trusted_folder(text: str, directory: str) -> str:
    """Appends one JSON string to the trustedFolders array, creating the key at the top of the root
    object when it is missing, and leaves all other text as it was."""
    entry = json.dumps(directory, ensure_ascii=False)
    key = re.search(r'"trustedFolders"\s*:\s*\[', text)
    if not key:
        root = re.search(r'^\{', text, re.MULTILINE)
        if not root:
            raise RestartError('config.json has no root object to add trustedFolders to.')
        return text[:root.end()] + f'\n  "trustedFolders": [\n    {entry}\n  ],' + text[root.end():]
    # The closing bracket is the first ']' outside a string; paths may contain ']' themselves.
    in_string = False
    index = key.end()
    while index < len(text):
        char = text[index]
        if in_string:
            if char == '\\':
                index += 1
            elif char == '"':
                in_string = False
        elif char == '"':
            in_string = True
        elif char == ']':
            break
        index += 1
    body = text[key.end():index]
    if not body.strip():
        return text[:key.end()] + f'\n    {entry}\n  ' + text[key.end():]
    last = key.end() + len(body.rstrip())
    indent = re.match(r'\s*?\n([ \t]*)', body)
    return text[:last] + f',\n{indent[1] if indent else " "}{entry}' + text[last:]
