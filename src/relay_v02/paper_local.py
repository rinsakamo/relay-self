"""A local Paper process owns its input independently of the Console.

The directory lease, exact child and generation-specific stdin are authoritative.
A listener or log alone is never permission to control a process.
"""

import asyncio
import fcntl
import json
import logging
import os
import re
import socket
import stat
import subprocess
import threading
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path
from uuid import UUID, uuid4, uuid5

from .console_auth import _object
from .paper_world import OwnedPaper, PaperSample, PaperWorld
from .state import require

_LOG = logging.getLogger("uvicorn.error")
_JAVA = Path("/usr/bin/java")
_DIRECTORY = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW
_PRIVATE = os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK
_WORLD_NAME = re.compile(r"[A-Za-z0-9_.-]{1,64}")


@dataclass(frozen=True, slots=True)
class _Child:
    generation: UUID
    pid: int
    lease: int
    port: int

    @classmethod
    def from_document(cls, record):
        require(type(record) is dict and set(record) == {"generation", "pid", "lease", "port"})
        generation = UUID(hex=record["generation"])
        require(generation.hex == record["generation"])
        require(
            all(type(record[k]) is int and record[k] >= 3 for k in ("pid", "lease"))
            and type(record["port"]) is int and 0 < record["port"] <= 65535
        )
        return cls(generation, record["pid"], record["lease"], record["port"])


class _Busy(Exception):
    """The local ownership lease is held by another actor."""


@contextmanager
def _exclusive(directory):
    fd = os.open(directory, _DIRECTORY)
    try:
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            raise _Busy from None
        yield fd
    finally:
        # When passed to Java, a copy retains this same open-file lease.
        os.close(fd)


def _inode(info):
    return info.st_dev, info.st_ino


def _read(path, limit, *, private=False):
    with os.fdopen(os.open(path, _PRIVATE), "rb") as file:
        info = os.fstat(file.fileno())
        require(stat.S_ISREG(info.st_mode) and info.st_size <= limit, "invalid Paper control file")
        if private:
            require(info.st_uid == os.getuid() and not info.st_mode & 0o077)
        raw = file.read(limit + 1)
    require(len(raw) <= limit, "oversize Paper control file")
    return raw


def _prepared(directory):
    jar = (directory / "paper.jar").lstat()
    require(stat.S_ISREG(jar.st_mode) and jar.st_size, "prepared paper.jar required")
    require(_JAVA.is_file() and os.access(_JAVA, os.X_OK), "Java required at /usr/bin/java")
    for setting in ("eula.txt", "server.properties"):
        raw = _read(directory / setting, 65536).decode("latin1")
        properties = {}
        for line in raw.splitlines():
            if not (line := line.strip()) or line.startswith(("#", "!")):
                continue
            key, sep, value = line.partition("=")
            require(sep and re.fullmatch(r"[a-zA-Z0-9_.-]+", key) and key not in properties
                    and not value.endswith("\\"), "use unique Paper property keys without continuations")
            properties[key] = value.strip()
        if setting == "eula.txt":
            require(properties.get("eula") == "true", "Paper EULA must already be accepted")
    require(all(properties.get(k, "false") == "false" for k in (
        "enable-rcon", "enable-query", "enable-jmx-monitoring", "management-server-enabled",
    )), "disable Paper's additional management listeners")
    world = properties.get("level-name", "world")
    require(_WORLD_NAME.fullmatch(world) and world not in (".", ".."), "use a local level name")
    require(not any((directory / (world + suffix)).is_symlink()
                    for suffix in ("", "_nether", "_the_end")), "no linked world folders")


class LocalPaper:
    """One explicitly prepared WSL/Linux Paper directory and one configured port."""

    def __init__(self, directory, target):
        info = directory.stat()
        require(stat.S_ISDIR(info.st_mode) and info.st_uid == os.getuid()
                and not info.st_mode & 0o022, "Paper directory must be owned by this user")
        self.directory, self.target = directory, target
        self.control = directory / ".relay-paper"
        self.record = self.control / "owner.json"
        self.empty = uuid4()

    def controller(self):
        return PaperWorld(self.target, read=self.read, launch_if_stopped=self.launch,
                          allow_management=True, recover_owned=self.recover)

    def _control(self):
        info = self.control.lstat()
        require(stat.S_ISDIR(info.st_mode) and info.st_uid == os.getuid()
                and stat.S_IMODE(info.st_mode) == 0o700, "invalid Paper control directory")

    def _record(self):
        try:
            self._control()
            return _Child.from_document(json.loads(_read(self.record, 384, private=True),
                                                  object_pairs_hook=_object))
        except FileNotFoundError:
            return None

    def _path(self, child, suffix):
        return self.control / (child.generation.hex + suffix)

    def _identity(self, child):
        if child is None or child.port != self.target.port:
            return False
        try:
            mine = self._path(child, ".input").lstat()
            proc = Path(f"/proc/{child.pid}")
            return (
                stat.S_ISFIFO(mine.st_mode) and mine.st_uid == os.getuid()
                and stat.S_IMODE(mine.st_mode) == 0o600
                and _inode((proc / "fd/0").stat()) == _inode(mine)
                and _inode((proc / f"fd/{child.lease}").stat()) == _inode(self.directory.stat())
            )
        except FileNotFoundError:
            return False

    def _listening(self, child):
        # Paper is started with preferIPv4Stack and an explicit 127.0.0.1 bind.
        # Observe the owned Java listener, not merely a connection to that port.
        address = f"0100007F:{child.port:04X}"
        with open("/proc/net/tcp", encoding="ascii") as source:
            listeners = {row[9] for line in source if len(row := line.split()) >= 10
                         and row[1] == address and row[3] == "0A"}
        if not listeners:
            return False
        try:
            with os.scandir(f"/proc/{child.pid}/fd") as entries:
                for entry in entries:
                    try:
                        handle = os.readlink(entry.path)
                    except FileNotFoundError:
                        continue
                    if handle.startswith("socket:[") and handle[8:-1] in listeners:
                        return True
        except FileNotFoundError:
            pass
        return False

    def _port_free(self):
        try:
            with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as port:
                # The earlier Java connection's TIME_WAIT is not its listener.
                port.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
                port.bind(("127.0.0.1", self.target.port))
        except OSError:
            return False
        return True

    def _sample(self, child):
        if self._identity(child):
            if self._path(child, ".stop").exists():
                status = "STOPPING"
            else:
                status = "RUNNING" if self._listening(child) else "STARTING"
            return PaperSample(self.target, child.generation, status)
        return PaperSample(self.target, self.empty, "UNKNOWN")

    def _idle(self, previous):
        generation = self.empty if previous is None else uuid5(previous.generation, "stopped")
        return PaperSample(self.target, generation, "STOPPED")

    def _status(self):
        child = self._record()
        try:
            with _exclusive(self.directory):
                # An unknown or external listener is not an empty slot.
                if not self._identity(child) and self._port_free():
                    return self._idle(child)
        except _Busy:
            return self._sample(child)
        return PaperSample(self.target, self.empty, "UNKNOWN")

    async def read(self):
        # Polling /proc should not hold up the HTTP event loop.
        return await asyncio.to_thread(self._status)

    def _start(self, expected, end):
        with _exclusive(self.directory) as lease:
            old = self._record()
            if self._identity(old) or not self._port_free() or self._idle(old) != expected:
                return None
            try:
                _prepared(self.directory)
            except (OSError, ValueError):
                return None
            end.check()
            self.control.mkdir(mode=0o700, exist_ok=True)
            self._control()
            generation = uuid4()
            fifo = self.control / (generation.hex + ".input")
            os.mkfifo(fifo, 0o600)
            # Linux O_RDWR on a FIFO lets Java retain a writer as well as its reader.
            # Closing this Console (or any request writer) cannot signal EOF.
            reader = os.open(fifo, os.O_RDWR | os.O_NOFOLLOW)
            try:
                end.check()
                process = subprocess.Popen(
                    [str(_JAVA), "-Djava.net.preferIPv4Stack=true", "-Xms256m", "-Xmx1536m",
                     "-jar", "paper.jar", "--host", "127.0.0.1", "--port", str(self.target.port),
                     "--nogui", "--nojline"],
                    cwd=self.directory, stdin=reader, stdout=subprocess.DEVNULL,
                    stderr=subprocess.DEVNULL, start_new_session=True, pass_fds=(lease,),
                )
            except BaseException:
                fifo.unlink()
                raise
            finally:
                os.close(reader)
            def reap():
                code = process.wait()
                _LOG.info("Owned Paper pid=%d generation=%s exited: %d", process.pid, generation, code)

            threading.Thread(target=reap, daemon=True).start()
            child = _Child(generation, process.pid, lease, self.target.port)
            # The child retains the lease if the Console dies before this atomic
            # publish; a second Console then fails closed rather than adopting it.
            pending = self.control / (generation.hex + ".owner")
            with os.fdopen(os.open(pending, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600), "w") as file:
                json.dump(dict(generation=generation.hex, pid=child.pid,
                               lease=child.lease, port=child.port), file)
            os.replace(pending, self.record)
            if old is not None:
                for suffix in (".input", ".stop"):
                    self._path(old, suffix).unlink(missing_ok=True)
            return self._owner(child)

    async def launch(self, expected, end):
        try:
            return end.issue_authorized(lambda: self._start(expected, end))
        except _Busy:
            return None

    def recover(self, sample):
        child = self._record()
        if child is not None and self._sample(child) == sample:
            return self._owner(child)
        return None

    def _owner(self, child):
        async def stop(sample, end):
            return end.issue_authorized(lambda: self._write(child, sample, end, None))

        async def say(sample, line, end):
            result = end.issue_authorized(lambda: self._write(child, sample, end, line))
            # A successful write proves neither Paper execution nor delivery.
            return "UNKNOWN" if result else "REJECTED"

        return OwnedPaper(self.target, child.generation, stop, say)

    def _write(self, child, sample, end, line):
        self._control()
        try:
            with _exclusive(self.control):
                if self._record() != child or self._sample(child) != sample or sample.status != "RUNNING":
                    return False
                return self._dispatch(child, end, line)
        except _Busy:
            # A nonblocking response cannot enqueue or replay commands.
            raise TimeoutError from None

    def _dispatch(self, child, end, line):
        path = self._path(child, ".input")
        writer = os.open(path, os.O_WRONLY | os.O_NONBLOCK | os.O_NOFOLLOW)
        try:
            info = os.fstat(writer)
            if (not stat.S_ISFIFO(info.st_mode)
                    or _inode(info) != _inode(path.lstat()) or not self._identity(child)):
                return False
            stop = self._path(child, ".stop") if line is None else None
            payload = b"stop\n" if stop else b"minecraft:tellraw @a " + json.dumps(
                line.component(), ensure_ascii=False, separators=(",", ":")
            ).encode("utf-8") + b"\n"
            require(len(payload) <= os.fpathconf(writer, "PC_PIPE_BUF"), "Paper command too long")
            end.check()
            if stop is not None:
                # Consume stop for this generation before any potentially ambiguous write.
                os.close(os.open(stop, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600))
            try:
                end.check()
            except TimeoutError:
                if stop is not None:
                    stop.unlink()
                raise  # Proven not issued, not a reason to replay automatically.
            try:
                issued = os.write(writer, payload)
            except (BlockingIOError, BrokenPipeError):
                if stop is not None:
                    stop.unlink()
                return False  # Atomic pipe write failed with zero bytes.
            if issued != len(payload):
                raise OSError("Paper command outcome unknown")
            if stop is not None:
                _LOG.info("Owned Paper stop written: pid=%d generation=%s", child.pid, child.generation)
            return True
        finally:
            os.close(writer)
