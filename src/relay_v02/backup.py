"""RT11/12: publish complete daily bundles and restore only under the Self lock."""

import logging
import os
import re
import shutil
import sqlite3
from contextlib import closing
from datetime import datetime
from pathlib import Path
from tempfile import TemporaryDirectory
from time import monotonic, time_ns
from uuid import uuid4

from .memory import memory
from .state import require
from .storage import exclusive, read_json, restore, sync_dir

BUNDLE = ("self.json", "soul.txt", "save.json", "memory.sqlite3")
NORMAL = ("self.json", "soul.txt", "save_a.json", "save_b.json", "memory.sqlite3")
SIDECARS = tuple("memory.sqlite3" + suffix for suffix in ("-wal", "-shm", "-journal"))
RESTORE_MARKER = "restore.incomplete"
BACKUP_NAME = re.compile(r"\d{20}-(?:daily|manual)-\d{8}-[0-9a-f]{8}")


def copy_sync(source, destination):
    with source.open("rb") as src, destination.open("wb") as dest:
        shutil.copyfileobj(src, dest)
        dest.flush()
        os.fsync(dest.fileno())


def online_backup(source, destination, timeout=8):
    deadline = monotonic() + timeout

    def progress(status, remaining, total):
        if status != sqlite3.SQLITE_DONE and monotonic() >= deadline:
            raise TimeoutError("SQLite backup did not finish within the deadline")

    with (
        closing(
            sqlite3.connect(source.absolute().as_uri() + "?mode=ro", uri=True, timeout=0.1)
        ) as src,
        closing(sqlite3.connect(destination)) as dst,
    ):
        src.backup(dst, pages=64, progress=progress, sleep=0.025)
        require(dst.execute("PRAGMA quick_check").fetchall() == [("ok",)], "backup DB is corrupt")
    with destination.open("rb") as file:
        os.fsync(file.fileno())


def generations(directory):
    if not directory.is_dir():
        return []
    return sorted(
        p
        for p in directory.iterdir()
        if BACKUP_NAME.fullmatch(p.name)
        and not p.is_symlink()
        and p.is_dir()
        and all((p / f).is_file() for f in BUNDLE)
    )


def publish(state, directory, keep=7, *, kind="daily", day=None):
    """Call after a successful Save Point, on the sole save worker."""
    day = day or datetime.now().strftime("%Y%m%d")
    require(kind in ("daily", "manual") and day.isdigit() and len(day) == 8 and keep >= 1)
    base = directory / state.self_id
    base.mkdir(mode=0o700, exist_ok=True, parents=True)
    if kind == "daily" and any(f"-daily-{day}-" in p.name for p in generations(base)):
        return None
    name = f"{time_ns():020d}-{kind}-{day}-{uuid4().hex[:8]}"
    with TemporaryDirectory(dir=base, prefix=".writing-") as work:
        staging = Path(work) / "bundle"
        staging.mkdir(mode=0o700)
        for source, dest in (
            ("self.json", "self.json"),
            ("soul.txt", "soul.txt"),
            (state.current, "save.json"),
        ):
            copy_sync(state.root / source, staging / dest)
        online_backup(state.root / "memory.sqlite3", staging / "memory.sqlite3")
        with memory(staging, state.self_id):
            pass
        sync_dir(staging)
        os.replace(staging, base / name)
        sync_dir(base)
    # A clock rollback must not prune the newly published copy.
    others = [p for p in generations(base) if p.name != name]
    for old in others[: max(0, len(others) - keep + 1)]:
        try:
            if read_json(old / "self.json").get("self_id") != state.self_id:
                continue
            shutil.rmtree(old)
            sync_dir(base)
        except (OSError, ValueError):
            logging.warning("Unable to prune an old backup", exc_info=True)
    return name


def _prepare(root, bundle):
    marker = root / RESTORE_MARKER
    require(not marker.exists(), "explicit restore incomplete; resume or rollback")
    identity = read_json(root / "self.json")["self_id"]
    # Prepare both complete sides before publishing the incomplete marker.
    with TemporaryDirectory(dir=root, prefix=".restoring-") as work:
        staging = Path(work) / "ready"
        new, old = staging / "new", staging / "old"
        new.mkdir(mode=0o700, parents=True)
        old.mkdir(mode=0o700)
        for filename in BUNDLE:
            copy_sync(
                bundle / filename, new / ("save_a.json" if filename == "save.json" else filename)
            )
        self_state = restore(new)
        require(self_state.self_id == identity, "foreign backup")
        with memory(new, identity):
            pass
        for filename in (*NORMAL, *SIDECARS):
            if (root / filename).exists():
                copy_sync(root / filename, old / filename)
        for path in (new, old, staging):
            sync_dir(path)
        os.replace(staging, marker)
        sync_dir(root)


def _install(root, source):
    for filename in (*SIDECARS, *NORMAL):
        if (source / filename).is_file():
            with TemporaryDirectory(dir=root, prefix=".install-") as work:
                prepared = Path(work) / filename
                copy_sync(source / filename, prepared)
                os.replace(prepared, root / filename)
        else:
            (root / filename).unlink(missing_ok=True)
        # If interrupted, the fixed marker prevents ordinary startup.
        sync_dir(root)


def restore_bundle(root, bundle=None, *, rollback=False):
    with exclusive(root, restoring=True):
        marker = root / RESTORE_MARKER
        if bundle is not None:
            require(not rollback, "select one restore operation")
            _prepare(root, bundle)
        require(marker.is_dir() and not marker.is_symlink(), "no incomplete restore")
        selected = marker / ("old" if rollback else "new")
        _install(root, selected)
        installed = restore(root)
        with memory(root, installed.self_id):
            pass
        sync_dir(root)
        retired = root / (".restored-" + uuid4().hex)
        os.replace(marker, retired)
        sync_dir(root)
        # Post-commit housekeeping is not part of restore validity.
        shutil.rmtree(retired, ignore_errors=True)
        return installed.generation
