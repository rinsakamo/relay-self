"""Prepare a stopped Self + same Paper save in a new, disarmed directory.

This is an offline trial preparation tool, not a Runtime recovery operation.
The caller must establish that the two source directories are the same
settled trial. It never starts Paper, Native, Studio, or a model.
"""
import argparse
import fcntl
import gzip
import json
import os
import re
import shutil
import sqlite3
import stat
import sys
from contextlib import ExitStack, closing
from hashlib import md5, sha256
from pathlib import Path
from uuid import UUID

from adapters.mineflayer.v02_effects import EffectJournal
from relay_v02.backup import NORMAL, RESTORE_MARKER, copy_sync
from relay_v02.minecraft_dev import ObservationStartup
from relay_v02.state import require
from relay_v02.storage import restore, sync_dir
from relay_v02.studio_viewer_store import StudioViewerStore
from tools.v02_stage_c import _file, _offline, report

# Prepared server inputs, not old process owners, logs, or Console credentials.
PAPER_FILES = ("paper.jar", "eula.txt", "server.properties", "bukkit.yml", "spigot.yml",
               "commands.yml", "permissions.yml")
PAPER_DIRS = ("cache", "libraries", "versions", "plugins", "config")


def _hash(path):
    _file(path)
    digest = sha256()
    with path.open("rb") as stream:
        while chunk := stream.read(1024 * 1024):
            digest.update(chunk)
    return digest.hexdigest()


def _lock_directory(stack, path):
    require(path.is_dir() and not path.is_symlink(), "invalid source directory")
    fd = os.open(path, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    stack.callback(os.close, fd)
    # Compatible with the LocalPaper lease. Never acquire write access.
    fcntl.flock(fd, fcntl.LOCK_SH | fcntl.LOCK_NB)
    return fd


def _lock_level(stack, path):
    if not os.path.lexists(path):
        return
    _file(path)
    fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW)
    stack.callback(os.close, fd)
    # Java FileChannel exclusive lock conflicts with this POSIX read lock.
    fcntl.lockf(fd, fcntl.LOCK_SH | fcntl.LOCK_NB)


def _properties(path):
    _file(path)
    result = {}
    for raw in path.read_text(encoding="latin1").splitlines():
        if not (line := raw.strip()) or line.startswith(("#", "!")):
            continue
        key, sep, value = line.partition("=")
        require(sep and key not in result and not value.endswith("\\"), "ambiguous Paper settings")
        result[key] = value.strip()
    return result


def _world_paths(paper, username):
    p = _properties(paper / "server.properties")
    level = p.get("level-name", "world")
    require(re.fullmatch(r"[A-Za-z0-9_.-]{1,64}", level) and level not in (".",".."),
            "invalid local level name")
    ObservationStartup(int(p["server-port"]), username)
    require(p.get("server-ip") == "127.0.0.1" and p.get("online-mode") == "false"
            and all(p.get(key, "false") == "false" for key in (
                "enable-rcon","enable-query","enable-jmx-monitoring","management-server-enabled")),
            "resume requires the original isolated offline player/server")
    levels = tuple(paper / (level + suffix) for suffix in ("","_nether","_the_end")
                   if os.path.lexists(paper / (level + suffix)))
    require(levels and levels[0].name == level and all(x.is_dir() and not x.is_symlink() for x in levels),
            "existing Paper save required")
    # Equivalent to Java UUID.nameUUIDFromBytes("OfflinePlayer:" + username).
    player = UUID(bytes=md5(("OfflinePlayer:" + username).encode(), usedforsecurity=False).digest(), version=3)
    uid = levels[0] / "uid.dat"
    _file(uid)
    require(uid.stat().st_size == 16 and any(uid.read_bytes()), "invalid Paper world UID")
    level_dat, player_dat = levels[0] / "level.dat", levels[0] / "playerdata" / f"{player}.dat"
    for path in (level_dat,player_dat):
        _file(path)
        # Check complete compressed payload; do not interpret this as a fresh
        # Body observation or change player NBT.
        with gzip.open(path,"rb") as stream:
            raw = stream.read(32 * 1024 * 1024 + 1)
        require(raw[:1] == b"\x0a" and len(raw) <= 32 * 1024 * 1024, "invalid saved NBT")
    return levels,(uid,level_dat,player_dat)


def _walk_files(directory):
    require(directory.is_dir() and not directory.is_symlink(), "invalid Paper input directory")
    def fail(error):
        raise error
    for parent, dirs, files in os.walk(directory, followlinks=False,onerror=fail):
        parent = Path(parent)
        for name in dirs:
            info = (parent / name).lstat()
            require(stat.S_ISDIR(info.st_mode), "linked Paper directory")
        for name in files:
            path = parent / name
            _file(path)
            # Old Java lease never becomes a new owner's lease.
            if name != "session.lock":
                yield path


def _paper_inputs(paper, levels):
    files = [paper / name for name in PAPER_FILES if os.path.lexists(paper / name)]
    require(all(paper / name in files for name in PAPER_FILES[:3]), "missing prepared Paper inputs")
    dirs = (*levels, *(paper / name for name in PAPER_DIRS if os.path.lexists(paper / name)))
    for directory in dirs:
        files.extend(_walk_files(directory))
    for path in files:
        _file(path)
    return tuple(sorted(set(files)))


def _check_sqlite(path, identity, *, memory):
    uri = path.absolute().as_uri() + "?mode=ro&immutable=1"
    with closing(sqlite3.connect(uri, uri=True)) as db:
        require(db.execute("PRAGMA quick_check").fetchall() == [("ok",)], "copied SQLite corruption")
        columns = "self_id,format_version" if memory else "self_id"
        expected = [(identity,1)] if memory else [(identity,)]
        require(db.execute(f"SELECT {columns} FROM identity").fetchall() == expected, "foreign copied SQLite")


def prepare(source_self, source_paper, destination, *, username, generation, studio_world=None):
    source_self, source_paper, destination = (Path(x).absolute() for x in
                                              (source_self,source_paper,destination))
    require(all(x.resolve(strict=True) == x for x in (source_self,source_paper,destination.parent))
            and not source_self.is_relative_to(source_paper)
            and not source_paper.is_relative_to(source_self)
            and not any(destination.is_relative_to(x) or x.is_relative_to(destination)
                        for x in (source_self,source_paper)), "distinct canonical source/output paths required")
    require(type(generation) is int and generation >= 1, "explicit Save Point generation required")
    require(not os.path.lexists(destination), "new isolated output required")

    with ExitStack() as stack:
        require((source_self / "self.lock").is_file(), "original Self lock required")
        stack.enter_context(_offline(source_self))
        _lock_directory(stack,source_paper)
        levels, witnesses = _world_paths(source_paper,username)
        require((levels[0] / "session.lock").is_file(), "original Paper save lock required")
        for level in levels:
            _lock_level(stack, level / "session.lock")
        require(_world_paths(source_paper,username) == (levels,witnesses),
                "Paper save changed before its read lease")
        state = restore(source_self)
        census = report(source_self)
        prefix = census["memory_checkpoint_session_prefix"]
        require(state.generation == generation and census["generation"] == generation
                and not census["unreadable_save_slots"] and prefix is not None and prefix["status"] == "COMPLETE"
                and census["missing_retained"] == census["mismatched_retained"] == 0
                and census["world_ledger"].get("unresolved") == 0, "unqualified stopped checkpoint")
        _check_sqlite(source_self / "memory.sqlite3", state.self_id, memory=True)
        _check_sqlite(source_self / "world.sqlite3", state.self_id, memory=False)

        self_files = tuple(source_self / name for name in (*NORMAL,"world.sqlite3")
                           if os.path.lexists(source_self / name))
        paper_files = _paper_inputs(source_paper,levels)
        sources = {path: Path("self") / path.name for path in self_files}
        sources.update({path:Path("paper") / path.relative_to(source_paper) for path in paper_files})
        viewer = None
        if studio_world is not None:
            viewer = StudioViewerStore(source_self,state.self_id,studio_world)
            vfd = _lock_directory(stack,viewer.directory)
            require(viewer._read(vfd) is not None,"missing original private viewer registry")
        if viewer is not None:
            # Its destination is path-derived and must be recomputed below.
            sources[viewer.directory / "viewers.json"] = None
        before = {path:_hash(path) for path in sources}
        # No authority to launch comes from this snapshot or the output marker.
        destination.mkdir(mode=0o700)
        try:
            dst_self = destination / "self"
            dst_self.mkdir(mode=0o700)
            marker = dst_self / RESTORE_MARKER
            marker.mkdir(mode=0o700)
            (dst_self / "self.lock").touch(mode=0o600, exist_ok=False)
            if viewer is not None:
                target_view = StudioViewerStore(dst_self,state.self_id,studio_world)
                sources[viewer.directory / "viewers.json"] = (
                    target_view.directory.relative_to(destination) / "viewers.json")
            for path, name in sources.items():
                output = destination / name
                output.parent.mkdir(mode=0o700,parents=True,exist_ok=True)
                copy_sync(path,output)
                output.chmod(0o600)
                require(_hash(output) == before[path], "copied file differs")
            copied = restore(dst_self)
            require(copied.self_id == state.self_id and copied.generation == generation,
                    "copied Self identity/generation mismatch")
            _check_sqlite(dst_self / "memory.sqlite3",state.self_id,memory=True)
            _check_sqlite(dst_self / "world.sqlite3",state.self_id,memory=False)
            require(EffectJournal(dst_self / "world.sqlite3",state.self_id).ready(),
                    "unsettled physical ledger; refuse new Native connection")
            if viewer is not None:
                require(target_view.load() == viewer._read(vfd), "copied viewer identity mismatch")
            require(_paper_inputs(source_paper,levels) == paper_files
                    and all(_hash(path) == before[path] == _hash(destination / name)
                            for path,name in sources.items()), "source/copy changed during preparation")
            require(restore(source_self).generation == generation, "source Save Point changed")
            manifest = dict(status="DISARMED_COPY_READY", generation=generation,
                            self_id=state.self_id, continuity_sequence=state.continuity.sequence,
                            world_name=levels[0].name, username=username, levels=[p.name for p in levels],
                            world_uid_sha256=before[witnesses[0]],level_dat_sha256=before[witnesses[1]],
                            playerdata_sha256=before[witnesses[2]],viewer_registry_copied=viewer is not None,
                            physical_ledger_ready=True,
                            files={str(name):before[path] for path,name in sources.items()})
            with (destination / "resume-manifest.json").open("x",encoding="utf-8") as stream:
                json.dump(manifest,stream,indent=2)
                stream.flush()
                os.fsync(stream.fileno())
            for directory,_,_ in os.walk(destination,topdown=False):
                sync_dir(Path(directory))
            marker.rmdir()
            sync_dir(dst_self)
            sync_dir(destination.parent)
            return manifest
        except BaseException:
            # Only this exclusive newly-created output directory is discarded.
            shutil.rmtree(destination)
            raise


def main():
    parser=argparse.ArgumentParser(description=__doc__,allow_abbrev=False)
    parser.add_argument("--self",required=True,type=Path)
    parser.add_argument("--paper",required=True,type=Path)
    parser.add_argument("--destination",required=True,type=Path)
    parser.add_argument("--username",required=True)
    parser.add_argument("--generation",required=True,type=int)
    parser.add_argument("--studio-world")
    args=parser.parse_args()
    try:
        result=prepare(args.self,args.paper,args.destination,username=args.username,
                       generation=args.generation,studio_world=args.studio_world)
    except (OSError,ValueError,KeyError,sqlite3.Error,RuntimeError) as error:
        print(f"Resume preparation blocked: {error}",file=sys.stderr)
        return 2
    # Keep identities and individual file paths in the private local manifest.
    print(json.dumps({key:result[key] for key in (
        "status","generation","continuity_sequence","viewer_registry_copied","physical_ledger_ready")}))
    return 0


if __name__ == "__main__":
    sys.exit(main())
