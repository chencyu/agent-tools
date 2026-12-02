"""Reading the agent's own command line the way its argument parser binds it."""

import re
from collections.abc import Iterator, Sequence
from dataclasses import dataclass

from .sdk import ArgGroup, Kind, Option, RestartError, Sdk


@dataclass(frozen=True)
class OptionRead:
    names: tuple[str, ...]
    kind: Kind
    value: str | None


def option_end(tokens: Sequence[str], start: int, kind: Kind) -> int:
    """Index one past the values the agent's parser would bind to the option at `start`."""
    end = start + 1

    def takes_value() -> bool:
        return end < len(tokens) and not tokens[end].startswith('-')

    if kind == 'required':
        if end < len(tokens):
            end += 1
    elif kind == 'optional':
        if takes_value():
            end += 1
    elif kind == 'variadic':
        while takes_value():
            end += 1
    return end


def read_option_token(token: str, sdk: Sdk, table: dict[str, Option], exe: str) -> OptionRead:
    """What one option token sets: canonical names, the arity of the words after it, and the value
    it carries itself. Both parsers accept -xVALUE and bundled short flags -xy; those are split
    only when the whole token is no spelling of its own (claude's -d2e is one)."""
    name, separator, inline = token.partition('=')
    inline_value = inline if separator else None
    option = sdk.resolve_option(table, name, exe)
    if option:
        return OptionRead((option.name,), option.kind, inline_value)
    bundled = re.fullmatch(r'-(\w)(.+)', token)
    if bundled:
        short = sdk.resolve_option(table, f'-{bundled[1]}', exe)
        if short and short.kind != 'none':
            return OptionRead((short.name,), short.kind, bundled[2])
        if short:
            names = []
            for char in token[1:]:
                flag = sdk.resolve_option(table, f'-{char}', exe)
                names.append(flag.name if flag else f'-{char}')
            return OptionRead(tuple(names), 'none', None)
    return OptionRead((name,), sdk.unknown_option_kind, inline_value)


def arg_groups(tokens: Sequence[str], sdk: Sdk, table: dict[str, Option], exe: str) -> Iterator[ArgGroup]:
    """The tokens as the parser binds them: each group is an option with its values, or a
    positional, and everything after `--` is one positional group."""
    i = 0
    while i < len(tokens):
        token = tokens[i]
        if token == '--' or not token.startswith('-'):
            end = len(tokens) if token == '--' else i + 1
            yield ArgGroup(tuple(tokens[i:end]), positional=True)
            i = end
            continue
        read = read_option_token(token, sdk, table, exe)
        # An inline value fills a single-value option; a variadic one goes on taking words.
        kind: Kind = 'none' if read.value is not None and read.kind != 'variadic' else read.kind
        end = option_end(tokens, i, kind)
        values = ([read.value] if read.value is not None else []) + list(tokens[i + 1:end])
        yield ArgGroup(tuple(tokens[i:end]), names=read.names, kind=read.kind, values=tuple(values))
        i = end


def kept_launch_args(launch_args: Sequence[str], sdk: Sdk, table: dict[str, Option], exe: str) -> list[str]:
    """The launch args minus what chose or seeded the original conversation. Positional args are
    the initial prompt (claude) or a subcommand (copilot), neither of which belongs in a resume."""
    return [
        token
        for group in arg_groups(launch_args, sdk, table, exe)
        if not group.positional and not set(group.names) & sdk.session_selectors
        for token in group.tokens
    ]


def assert_extra_args(groups: Sequence[ArgGroup], sdk: Sdk) -> None:
    """Refuses any extra arg that would not be a relaunch option: a stray value, a positional, or an
    option that chooses the conversation (it would contest --resume) or never starts an interactive one."""
    for group in groups:
        token = group.tokens[0]
        if group.positional:
            raise RestartError(
                f"Extra args take only options, but '{token}' is not one or its value. Pass the first message "
                "with --prompt; give an option the parser cannot place its value as --opt=value.")
        if set(group.names) & sdk.session_selectors:
            raise RestartError(f'Extra args cannot carry {token}: the restart itself chooses the conversation to resume.')
        if set(group.names) & sdk.extra_arg_rejects:
            raise RestartError(f'Extra args cannot carry {token}: it ends the launch or starts no interactive session.')
        if group.kind == 'required' and not group.values:
            raise RestartError(f'Extra args: {token} needs a value.')
