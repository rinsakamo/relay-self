"""Display-only RC18 snapshot of one explicitly granted local Paper latest.log.

Paper 1.21.8, default async public chat shape only. A rendered name is not
a verified identity, even without a Not Secure marker. Never an input to
Self, proof of server liveness, or a source of command or reply authority.
"""

import asyncio
import os
import re
import stat
from contextlib import contextmanager
from dataclasses import dataclass, field
from pathlib import Path

from .console_chat import PublicLine
from .state import require

_TAIL_BYTES = 64 * 1024
# Keep Paper's literal warning in the displayed label, never as a trust bit.
# No other headers, channels, or decorations. 768 bytes covers 256 UTF-16 units.
_CHAT = re.compile(
    rb"\[(?:[01][0-9]|2[0-3]):[0-5][0-9]:[0-5][0-9]\] "
    rb"\[Async Chat Thread - #(?:0|[1-9][0-9]{0,9})/INFO\]: "
    rb"((?:\[Not Secure\] )?<[A-Za-z0-9_]{1,16}>) ([^\r\n]{1,768})\r?"
)


def _lines(tail):
    # Only LF (or CRLF) ends a record. Never promote a partial write.
    complete = tail.rpartition(b"\n")[0]
    rows = []
    for raw in reversed(complete.split(b"\n")):
        match = _CHAT.fullmatch(raw)
        if match is None:
            continue
        try:
            row = PublicLine(match[1].decode("ascii"), match[2].decode("utf-8"))
            if row.display()["text"].lstrip().startswith("/"):
                continue
        except ValueError:
            continue  # One malformed/oversize line doesn't poison the snapshot.
        rows.append(row)
        if len(rows) == 50:
            break
    # Unkeyed rolling snapshot. Neither text nor a file offset identifies
    # a source event across rotation. Equal utterances remain separate.
    return tuple(reversed(rows))


@contextmanager
def _directory(path):
    # Pin each parent separately. Resolving the path or applying O_NOFOLLOW
    # to just the file would still follow a redirected world/logs directory.
    flags = os.O_PATH | os.O_DIRECTORY | os.O_NOFOLLOW
    fd = os.open("/", flags)
    try:
        for part in path.parts[1:-1]:
            child = os.open(part, flags, dir_fd=fd)
            os.close(fd)
            fd = child
        yield fd
    finally:
        os.close(fd)


def _version(info):
    require(stat.S_ISREG(info.st_mode) and info.st_nlink == 1, "not a single regular log")
    return info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns, info.st_ctime_ns


def _snapshot(path):
    with _directory(path) as directory:
        initial = _version(os.stat(path.name, dir_fd=directory, follow_symlinks=False))
        fd = os.open(path.name, os.O_RDONLY | os.O_NONBLOCK | os.O_NOFOLLOW, dir_fd=directory)
        try:
            info = os.fstat(fd)
            require(_version(info) == initial, "log changed during open")
            offset = max(0, info.st_size - _TAIL_BYTES - 1)
            size = info.st_size - offset
            data = os.pread(fd, size, offset)
            require(len(data) == size, "short log read")
            # On rotation, replacement or concurrent edits, publish nothing
            # from this poll. The next ordinary poll reopens the configured path.
            with _directory(path) as current:
                final = _version(os.stat(path.name, dir_fd=current, follow_symlinks=False))
                require(final == initial, "unstable log")
        finally:
            os.close(fd)
    # One extra lookbehind byte distinguishes a genuine record boundary
    # from the same bytes inside a much longer (e.g. operational) line.
    return _lines(data.partition(b"\n")[2] if size > _TAIL_BYTES else data)


@dataclass(frozen=True)
class PaperChatLog:
    """No I/O on construction. Use as PaperChat(read=...) on local WSL2."""

    path: Path = field(repr=False)

    def __post_init__(self):
        path = self.path
        require(
            isinstance(path, Path)
            and path.anchor == "/"
            and 4 <= len(path.parts) <= 64
            and path.parts[-2:] == ("logs", "latest.log")
            and ".." not in path.parts
            and "\0" not in str(path),
            "expected an absolute Paper directory followed by /logs/latest.log",
        )

    async def __call__(self) -> tuple[PublicLine, ...]:
        # One bounded worker read, no file watcher, cursor, queue or replays.
        return await asyncio.to_thread(_snapshot, self.path)
