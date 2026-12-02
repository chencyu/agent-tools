"""Linux /proc readers shared by `__main__` and `worker`."""

import os
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path


@dataclass(frozen=True)
class ProcStat:
    state: str
    ppid: int
    pgrp: int
    session: int
    tty_nr: int
    tpgid: int


def read_stat(pid: int) -> ProcStat | None:
    try:
        text = Path(f'/proc/{pid}/stat').read_text()
    except OSError:
        return None
    # The command name may contain spaces and parentheses, so the fields start after the last ')'.
    fields = text[text.rindex(')') + 2:].split()
    return ProcStat(fields[0], int(fields[1]), int(fields[2]), int(fields[3]), int(fields[4]), int(fields[5]))


def is_alive(pid: int) -> bool:
    stat = read_stat(pid)
    return stat is not None and stat.state not in ('Z', 'X')


def read_argv(pid: int) -> list[str]:
    try:
        raw = Path(f'/proc/{pid}/cmdline').read_bytes()
    except OSError:
        return []
    return [part.decode(errors='surrogateescape') for part in raw.split(b'\0')[:-1]]


def read_comm(pid: int) -> str:
    try:
        return Path(f'/proc/{pid}/comm').read_text().strip()
    except OSError:
        return ''


def nearest_ancestor(start: int, matches: Callable[[int], bool]) -> int | None:
    """The closest process above `start` for which `matches` holds."""
    stat = read_stat(start)
    while stat is not None and stat.ppid > 1:
        if matches(stat.ppid):
            return stat.ppid
        stat = read_stat(stat.ppid)
    return None


def tty_device(tty_nr: int) -> tuple[int, int]:
    """(major, minor) of the controlling terminal as encoded in /proc/<pid>/stat."""
    return (tty_nr >> 8) & 0xFFF, (tty_nr & 0xFF) | ((tty_nr >> 12) & 0xFFF00)


def device_of(path: str) -> tuple[int, int]:
    rdev = os.stat(path).st_rdev
    return os.major(rdev), os.minor(rdev)
