"""Private owner identity registry. Outside cognition, Self backups and restore."""
import fcntl
import json
import os
import re
import stat
from contextlib import contextmanager
from hashlib import sha256
from pathlib import Path
from uuid import uuid4

from .chat import valid_text
from .state import valid_id

MAX_VIEWERS = 64
_MAX_BYTES = 32 * 1024
_HEX = re.compile(r"[0-9a-f]{32}")
_WORLD = re.compile(r"[a-zA-Z0-9_.-]{1,64}")
_FILENAME = "viewers.json"


def valid_display_name(name):
    return (valid_text(name) and len(name) <= 64
            and not any(ord(char) < 32 for char in name))


def _object(pairs):
    result = dict(pairs)
    if len(result) != len(pairs):
        raise ValueError("duplicate private viewer field")
    return result


def _private(info, directory=False):
    if (info.st_uid != os.geteuid() or info.st_mode & 0o077
            or not (stat.S_ISDIR(info.st_mode) if directory else stat.S_ISREG(info.st_mode))
            or (not directory and info.st_nlink != 1)):
        raise ValueError("private viewer storage must be locally owned and private")


class StudioViewerStore:
    """Bounded atomic owner store, separate from Self save/rollback."""
    def __init__(self, root, self_id, world_id):
        if not valid_id(self_id) or type(world_id) is not str or not _WORLD.fullmatch(world_id):
            raise ValueError("invalid private viewer identity scope")
        root = Path(root).resolve(strict=True)
        key = sha256(json.dumps([str(root), self_id, world_id], ensure_ascii=True).encode()).hexdigest()
        self.directory = root.parent / (".relay-studio-viewers-" + key)
        self.scope = self_id, world_id

    @contextmanager
    def _locked(self):
        self.directory.mkdir(mode=0o700, exist_ok=True)
        fd = os.open(self.directory, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
        try:
            _private(os.fstat(fd), directory=True)
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
            yield fd
        finally:
            os.close(fd)

    def _encode(self, rows):
        return dict(format_version=1, self_id=self.scope[0], world_id=self.scope[1], viewers=rows)

    def _validate(self, doc):
        if (type(doc) is not dict or set(doc) != {"format_version", "self_id", "world_id", "viewers"}
                or type(doc["format_version"]) is not int or doc["format_version"] != 1
                or (doc["self_id"], doc["world_id"]) != self.scope
                or type(doc["viewers"]) is not dict or len(doc["viewers"]) > MAX_VIEWERS):
            raise ValueError("invalid private viewer store")
        rows = doc["viewers"]
        actors = set()
        for handle, row in rows.items():
            if (type(handle) is not str or not _HEX.fullmatch(handle)
                    or type(row) is not dict or set(row) != {"actor", "display_name"}
                    or type(row["actor"]) is not str or not _HEX.fullmatch(row["actor"])
                    or row["actor"] in actors or row["actor"] in rows
                    or not valid_display_name(row["display_name"])):
                raise ValueError("invalid private viewer entry")
            actors.add(row["actor"])
        return rows

    def _read(self, fd):
        try:
            file_fd = os.open(_FILENAME, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=fd)
        except FileNotFoundError:
            return None
        with os.fdopen(file_fd, "rb") as stream:
            _private(os.fstat(stream.fileno()))
            raw = stream.read(_MAX_BYTES + 1)
        if len(raw) > _MAX_BYTES:
            raise ValueError("oversize private viewer store")
        try:
            return self._validate(json.loads(raw, object_pairs_hook=_object))
        except (ValueError, RecursionError, UnicodeError) as exc:
            raise ValueError("invalid private viewer store") from exc

    def _write(self, fd, rows):
        doc = self._encode(rows)
        self._validate(doc)
        raw = json.dumps(doc, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
        if len(raw) > _MAX_BYTES:
            raise ValueError("oversize private viewer store")
        name = ".viewers-" + uuid4().hex
        file_fd = os.open(name, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600, dir_fd=fd)
        try:
            with os.fdopen(file_fd, "wb") as stream:
                stream.write(raw)
                stream.flush()
                os.fsync(stream.fileno())
            os.replace(name, _FILENAME, src_dir_fd=fd, dst_dir_fd=fd)
            os.fsync(fd)
        finally:
            try:
                os.unlink(name, dir_fd=fd)
            except FileNotFoundError:
                pass

    def load(self):
        with self._locked() as fd:
            rows = self._read(fd)
            if rows is None:
                rows = {}
                self._write(fd, rows)
            return rows

    def replace(self, expected, rows):
        with self._locked() as fd:
            if self._read(fd) != expected:
                raise ValueError("private viewer authority changed")
            self._write(fd, rows)
