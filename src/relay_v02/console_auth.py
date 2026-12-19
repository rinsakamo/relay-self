"""Console-only persistent browser session state (RC16/IMP28)."""

import fcntl
import hashlib
import json
import os
import re
import secrets
import stat
from contextlib import contextmanager
from pathlib import Path
from tempfile import NamedTemporaryFile
from time import time

LIFETIME = 365 * 24 * 60 * 60
WRITE_INTERVAL = 300
MAX_SESSIONS = 16
_MAX_BYTES = 8192
_ENCODING = re.compile(r"[A-Za-z0-9_-]{43}")
_DIGEST = re.compile(r"[0-9a-f]{64}")


class SessionStateError(ValueError):
    """Unreadable/invalid state must not be confused with empty state."""


def _digest(token):
    if isinstance(token, str) and _ENCODING.fullmatch(token):
        return hashlib.sha256(token.encode("ascii")).hexdigest()
    return None


def _object(pairs):
    result = dict(pairs)
    if len(result) != len(pairs):
        raise SessionStateError("duplicate session state field")
    return result


class ConsoleSessions:
    """Call issue only after password verification; never expose this state path."""

    def __init__(self, directory: Path, *, clock=time):
        self.directory, self.clock = Path(directory), clock
        self.path = self.directory / "sessions.json"

    @contextmanager
    def _locked(self, *, wait=True):
        self.directory.mkdir(mode=0o700, parents=True, exist_ok=True)
        fd = os.open(self.directory, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
        try:
            self._require_private(os.fstat(fd))
            fcntl.flock(fd, fcntl.LOCK_EX | (0 if wait else fcntl.LOCK_NB))
            yield fd
        finally:
            os.close(fd)

    @staticmethod
    def _require_private(info):
        if info.st_uid != os.geteuid() or info.st_mode & 0o077:
            raise SessionStateError("Console session storage must be private and locally owned")

    def _read_document(self, path):
        try:
            fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
        except FileNotFoundError:
            return {}
        with os.fdopen(fd, "rb") as source:
            info = os.fstat(source.fileno())
            self._require_private(info)
            if not stat.S_ISREG(info.st_mode):
                raise SessionStateError("session state is not a regular file")
            raw = source.read(_MAX_BYTES + 1)
        try:
            if len(raw) > _MAX_BYTES:
                raise SessionStateError("session state exceeds size limit")
            return json.loads(raw, object_pairs_hook=_object)
        except (ValueError, RecursionError) as exc:
            raise SessionStateError("invalid Console state file") from exc

    def _read(self):
        state = self._read_document(self.path)
        try:
            if not isinstance(state, dict) or len(state) > MAX_SESSIONS:
                raise SessionStateError("invalid session state")
            for key, record in state.items():
                if (
                    not _DIGEST.fullmatch(key)
                    or not isinstance(record, dict)
                    or record.keys() != {"last_used", "expires"}
                    or type(record["last_used"]) is not int
                    or type(record["expires"]) is not int
                    or record["last_used"] < 0
                    or record["expires"] != record["last_used"] + LIFETIME
                ):
                    raise SessionStateError("invalid session entry")
            return state
        except (ValueError, RecursionError) as exc:
            raise SessionStateError("invalid Console session file") from exc

    def _write(self, state, fd, *, path=None):
        with NamedTemporaryFile(
            dir=self.directory, mode="w", encoding="utf-8", delete_on_close=False
        ) as tmp:
            try:
                json.dump(state, tmp, separators=(",", ":"), sort_keys=True)
                tmp.flush()
                os.fsync(tmp.fileno())
                tmp.close()
                os.replace(tmp.name, self.path if path is None else path)
                os.fsync(fd)
            finally:
                Path(tmp.name).unlink(missing_ok=True)

    def _now(self):
        now = int(self.clock())
        if now < 0:
            raise SessionStateError("invalid Console clock")
        return now

    def issue(self, *, authorize=None):
        with self._locked() as fd:
            # Serialize verification and issuance with password rotation and revocation.
            if authorize is not None and not authorize():
                return None
            now = self._now()
            state = {key: rec for key, rec in self._read().items() if now < rec["expires"]}
            if len(state) >= MAX_SESSIONS:
                raise SessionStateError("Console session limit reached")
            while True:
                token = secrets.token_urlsafe(32)
                key = _digest(token)
                if key not in state:
                    break
            state[key] = {"last_used": now, "expires": now + LIFETIME}
            self._write(state, fd)
            return token

    def verify(self, token):
        key = _digest(token)
        if key is None:
            return False
        with self._locked() as fd:
            now = self._now()
            state = self._read()
            record = state.get(key)
            if record is None or now < record["last_used"] or now >= record["expires"]:
                return False
            # Coalesce polling writes. The durable deadline can lag last use by <5 min.
            if now - record["last_used"] >= WRITE_INTERVAL:
                state[key] = {"last_used": now, "expires": now + LIFETIME}
                self._write(state, fd)
            return True

    def while_current(self, token, issue):
        """Validate and issue synchronously under the same lock as revocation.

        The private state read is bounded; never wait to acquire this lock or
        hold it across a receipt wait. No refresh or other disk write here.
        """
        key = _digest(token)
        if key is None:
            return False, None
        with self._locked(wait=False):
            record = self._read().get(key)
            if record is None or not record["last_used"] <= self._now() < record["expires"]:
                return False, None
            return True, issue()

    def revoke(self, token):
        key = _digest(token)
        if key is None:
            return
        with self._locked() as fd:
            state = self._read()
            if key in state:
                del state[key]
                self._write(state, fd)

    def revoke_all(self):
        with self._locked() as fd:
            # Explicit trusted administrative reset can recover invalid state, too.
            self._write({}, fd)
