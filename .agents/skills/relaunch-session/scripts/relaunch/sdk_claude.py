"""Claude Code specifics."""

import json
import os
import re
import shutil
import subprocess
from collections.abc import Sequence
from pathlib import Path

from .sdk import ArgGroup, Kind, Option, RestartError, Sdk, git_output, values_of

OPTION_LINE = re.compile(r'^  (?:(-\w), )?(--[\w-]+)(?:, (--[\w-]+))?(?: ([<\[])[^>\]]*?(\.\.\.)?[>\]])?')


class ClaudeSdk(Sdk):
    name = 'claude'
    label = 'Claude Code'
    # Outside tmux: exiting Claude Code from an active turn takes one interrupt to cancel the turn
    # (plus one to clear typed-ahead input), then two presses at the idle prompt; a press sent right
    # after an abort can be dropped before the prompt settles, so keep pressing until claude exits.
    interrupt_presses = 10
    interrupt_interval = 0.5
    # In a pane claude runs /exit at once, also mid-turn, but asks first while background work runs.
    exit_blocked_pattern = 'Background work is running'
    # Options that choose or seed the conversation; a restart replaces them with --resume <this session>.
    # --remote and --prefill are hidden from --help.
    session_selectors = frozenset({
        '--resume', '--continue', '--session-id', '--fork-session', '--from-pr', '--teleport', '--cloud',
        '--remote', '--prefill'})
    # Options that end the launch without an interactive session.
    extra_arg_rejects = frozenset({'--help', '--version', '--print', '--init-only'})
    # A word after an option claude does not define is its positional prompt.
    unknown_option_kind: Kind = 'none'
    # `claude --version` prints without validating, so there is no dry run.
    extra_args_checked = False
    def __init__(self) -> None:
        self._program_bytes: bytes | None = None
        self._resolved: dict[str, Option | None] = {}

    def agent_pid(self) -> int | None:
        pid = os.environ.get('CLAUDE_PID')
        return int(pid) if pid and pid.isdigit() else None

    def session_id(self) -> str | None:
        return os.environ.get('CLAUDE_CODE_SESSION_ID')

    def command(self) -> str:
        return 'claude'

    def executable(self, argv0: str) -> str:
        # The running binary: an installed claude replaces its versioned file, so `claude` on PATH may be newer.
        return os.environ.get('CLAUDE_CODE_EXECPATH') or shutil.which(argv0) or argv0

    def option_table(self, exe: str) -> dict[str, Option]:
        table: dict[str, Option] = {}
        for line in subprocess.run([exe, '--help'], capture_output=True, text=True).stdout.splitlines():
            match = OPTION_LINE.match(line)
            if not match:
                continue
            if match[5]:
                kind: Kind = 'variadic'
            elif match[4] == '<':
                kind = 'required'
            elif match[4]:
                kind = 'optional'
            else:
                kind = 'none'
            option = Option(match[2], kind)
            for spelling in (match[1], match[2], match[3]):
                if spelling:
                    table[spelling] = option
        return table

    def resolve_option(self, table: dict[str, Option], spelling: str, exe: str) -> Option | None:
        """A spelling `--help` lacks is looked up in the claude executable, which holds every option's
        commander definition literal, hidden ones included (`--teammate-mode <mode>`, `"--agent-id <id>"`).
        Modern Bun builds pack strings without quotes, so matches scan narrow windows around each
        literal occurrence of `spelling` and avoid crossing `--` boundaries between adjacent strings."""
        if spelling in table:
            return table[spelling]
        if spelling in self._resolved:
            return self._resolved[spelling]
        if self._program_bytes is None:
            self._program_bytes = Path(exe).read_bytes()
        flag = r'(?:--[a-z0-9]+(?:-[a-z0-9]+)*|-[a-zA-Z0-9]+)'
        definition = re.compile(
            r'(?<!claude )(?<![/-])(?P<flags>(?:' + flag + r', )*' + re.escape(spelling) + r'(?:, ' + flag + r')*)'
            r'(?: (?P<open>[<\[])[^>\]"\r\n\x00]*?(?P<many>\.\.\.)?[>\]])?')
        needle = spelling.encode('latin-1')
        found: list[re.Match[str]] = []
        offset = 0
        while offset < len(self._program_bytes):
            idx = self._program_bytes.find(needle, offset)
            if idx < 0:
                break
            start = max(0, idx - 40)
            end = min(len(self._program_bytes), idx + len(needle) + 100)
            window = self._program_bytes[start:end].decode('latin-1')
            local_idx = idx - start
            for match in definition.finditer(window):
                f_start, f_end = match.span('flags')
                if not (f_start <= local_idx < f_end):
                    continue
                if match['flags'].startswith('-') and not match['flags'].startswith('--') and re.search(r'--[a-zA-Z0-9-]+$', window[:f_start]):
                    continue
                after = window[match.end():]
                if not match['open'] and re.match(r'[a-z0-9]|-(?!-)', after):
                    continue
                # A bare "--x" literal is any string, not evidence of a definition; a flag found only that way
                # stays unknown, which binds no value just as a flag does.
                if match['open'] or ', ' in match['flags']:
                    found.append(match)
            offset = idx + len(needle)
        option: Option | None = None
        if found:
            with_value = next((m for m in found if m['open']), None)
            if not with_value:
                kind: Kind = 'none'
            elif with_value['many']:
                kind = 'variadic'
            elif with_value['open'] == '<':
                kind = 'required'
            else:
                kind = 'optional'
            source = with_value or found[0]
            long_name = next((flag for flag in source['flags'].split(', ') if flag.startswith('--')), spelling)
            option = Option(long_name, kind)
        self._resolved[spelling] = option
        return option

    def test_resume_args(self, exe: str, resume_args: Sequence[str]) -> None:
        # commander prints --version before validating any other option, so no dry run can check the
        # relaunch args ahead of the exit; claude itself reports any error once relaunched.
        return

    def prompt_words(self, expression: str) -> str:
        # The initial prompt is claude's positional argument.
        return f' {expression}'

    # claude asks before --add-dir opens a directory no accepted workspace trust covers. Trust lives
    # in ~/.claude.json as projects[<key>].hasTrustDialogAccepted, keyed on the git repository root
    # (a worktree's main checkout), or outside a repository on the directory itself, which then
    # covers its subdirectories; a repository nested in a trusted directory is not covered.
    def _config_path(self) -> Path:
        return Path(os.environ.get('CLAUDE_CONFIG_DIR') or Path.home()) / '.claude.json'

    def relaunch_trust(self, kept: Sequence[ArgGroup], extra: Sequence[ArgGroup]) -> list[str]:
        # An answer at the dialog holds only for that run, so kept directories need trust as much as
        # extra ones. A relative path resolves against the launching shell's directory, which this
        # tool shell cannot see: an extra one is refused, a kept one is left to ask.
        for directory in values_of(extra, '--add-dir'):
            if not os.path.isabs(directory):
                raise RestartError(f"extra args: give --add-dir an absolute path, not '{directory}'.")
            if not os.path.isdir(directory):
                raise RestartError(f"extra args: --add-dir '{directory}' is not a directory.")
        try:
            projects = json.loads(self._config_path().read_text()).get('projects', {})
        except (OSError, ValueError):
            projects = {}
        trusted = [key for key, project in projects.items() if project.get('hasTrustDialogAccepted')]
        keys: list[str] = []
        for directory in [*values_of(kept, '--add-dir'), *values_of(extra, '--add-dir')]:
            if not os.path.isabs(directory) or not os.path.isdir(directory):
                continue
            key, in_repo = trust_key(directory)
            covered = any(entry == key or (not in_repo and key.startswith(entry + '/')) for entry in trusted)
            if not covered and key not in keys:
                keys.append(key)
        return keys

    def grant_trust(self, items: Sequence[str]) -> None:
        """Runs after the exit, so the exiting claude cannot overwrite the entry with the state it
        holds in memory; replaced through a temporary file so no reader sees it half written."""
        path = self._config_path()
        config = json.loads(path.read_text())
        projects = config.setdefault('projects', {})
        for key in items:
            projects.setdefault(key, {})['hasTrustDialogAccepted'] = True
        temp = path.with_name(f'{path.name}.relaunch-{os.getpid()}')
        temp.write_text(json.dumps(config, indent=2, ensure_ascii=False), encoding='utf-8')
        shutil.copymode(path, temp)
        os.replace(temp, path)


def trust_key(directory: str) -> tuple[str, bool]:
    common_dir = git_output(directory, 'rev-parse', '--path-format=absolute', '--git-common-dir')
    if common_dir:
        return os.path.dirname(common_dir), True
    return os.path.abspath(directory).rstrip('/') or '/', False
