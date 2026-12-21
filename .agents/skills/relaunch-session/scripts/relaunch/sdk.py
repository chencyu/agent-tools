"""What differs between the agents a restart can target; `__main__` and `worker` use it
through `load_sdk`."""

import subprocess
from abc import ABC, abstractmethod
from collections.abc import Iterable, Sequence
from dataclasses import dataclass
from typing import Literal

# How many words after an option the agent's parser binds to it.
Kind = Literal['none', 'required', 'optional', 'variadic']


class RestartError(Exception):
    """A refusal reported to the caller before the agent exits."""


@dataclass(frozen=True)
class Option:
    name: str
    kind: Kind


@dataclass(frozen=True)
class ArgGroup:
    """One option with its values, or one positional; `tokens` are the words as launched."""
    tokens: tuple[str, ...]
    positional: bool = False
    names: tuple[str, ...] = ()
    kind: Kind = 'none'
    values: tuple[str, ...] = ()


@dataclass(frozen=True)
class Payload:
    """What `__main__` hands the worker, as JSON."""
    sdk: str
    agent_pid: int
    shell_pid: int
    session_id: str
    tool_call_pid: int
    exit_only: bool
    pane: str = ''
    resume_args: tuple[str, ...] = ()
    trust: tuple[str, ...] = ()
    prompt_file: str = ''
    delay: float = 0


def values_of(groups: Iterable[ArgGroup], name: str) -> list[str]:
    return [value for group in groups if name in group.names for value in group.values]


def git_output(directory: str, *args: str) -> str | None:
    try:
        result = subprocess.run(['git', '-C', directory, *args], capture_output=True, text=True)
    except OSError:
        return None
    return result.stdout.strip() if result.returncode == 0 and result.stdout.strip() else None


class Sdk(ABC):
    name: str
    label: str
    # Outside tmux the exit interrupts: seconds between interrupts, and how many are sent before
    # giving up on a graceful exit.
    interrupt_presses: int
    interrupt_interval: float
    # In a tmux pane the exit command is typed into the input box after the prompt mark instead.
    input_prompt: str = '\u276f'
    exit_command: str = '/exit'
    # What the agent shows when it asks, rather than exits, because background work still runs.
    exit_blocked_pattern: str | None = None
    session_selectors: frozenset[str]
    extra_arg_rejects: frozenset[str]
    # Kind assumed for an option missing from the option table.
    unknown_option_kind: Kind
    # Whether test_resume_args can reject extra args the agent would refuse.
    extra_args_checked: bool = True

    @abstractmethod
    def agent_pid(self) -> int | None: ...

    @abstractmethod
    def session_id(self) -> str | None: ...

    @abstractmethod
    def command(self) -> str:
        """What the relaunch line runs: the program itself, so a shell function or alias of the
        same name cannot add arguments the process already received a second time."""

    @abstractmethod
    def executable(self, argv0: str) -> str:
        """Path of the agent's program, for reading its `--help` and its option definitions."""

    @abstractmethod
    def option_table(self, exe: str) -> dict[str, Option]: ...

    def resolve_option(self, table: dict[str, Option], spelling: str, exe: str) -> Option | None:
        return table.get(spelling)

    @abstractmethod
    def test_resume_args(self, exe: str, resume_args: Sequence[str]) -> None:
        """Raises RestartError when the agent would refuse the relaunch args."""

    @abstractmethod
    def prompt_words(self, expression: str) -> str:
        """The command-line words that pass the shell expression `expression` as the first prompt."""

    @abstractmethod
    def relaunch_trust(self, kept: Sequence[ArgGroup], extra: Sequence[ArgGroup]) -> list[str]:
        """What the relaunch needs trusted and the agent has not: opaque items for grant_trust."""

    @abstractmethod
    def grant_trust(self, items: Sequence[str]) -> None: ...

    def trust_targets(self, items: Sequence[str]) -> list[str]:
        """What to name to the user among the trust items."""
        return list(items)


def load_sdk(name: str) -> Sdk:
    if name == 'copilot':
        from .sdk_copilot import CopilotSdk
        return CopilotSdk()
    from .sdk_claude import ClaudeSdk
    return ClaudeSdk()
