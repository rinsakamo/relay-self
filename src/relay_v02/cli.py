import argparse
import asyncio
import json
import signal
import sqlite3
import sys
import tomllib
from pathlib import Path

from .backup import restore_bundle
from .control import endpoint, runtime_window
from .plugins import MockBackend, MockWorldBody, SurvivalWorld
from .runtime import start
from .state import nonempty, require
from .storage import create, exclusive


def config(path, creating):
    data = tomllib.loads(path.read_text(encoding="utf-8"))
    require(
        data.keys()
        <= {
            "directory",
            "world",
            "backend",
            "soul",
            "initial_self",
            "save_seconds",
            "backup_directory",
            "backup_retention",
            "backup_daily",
            "backup_time",
        },
        "unknown config key",
    )
    require(nonempty(data.get("directory")), "directory required")
    require(
        data.get("world", "mock") in ("mock", "mock_survival")
        and data.get("backend", "mock") == "mock",
        "only mock plugins available",
    )
    if creating or "soul" in data:
        require(nonempty(data.get("soul")), "soul text required")
    texts = data.get("initial_self", [])
    require(isinstance(texts, list) and all(nonempty(t) for t in texts), "invalid initial_self")
    interval = data.get("save_seconds", 60)
    require(type(interval) is int and 0 < interval <= 86400, "invalid save_seconds")
    directory = data.get("backup_directory")
    keep = data.get("backup_retention", 7)
    daily = data.get("backup_daily", True)
    time = data.get("backup_time", "00:00")
    require(directory is None or nonempty(directory), "invalid backup directory")
    require(type(keep) is int and 1 <= keep <= 365, "invalid backup retention")
    require(type(daily) is bool, "invalid backup_daily")
    require(
        isinstance(time, str)
        and len(time) == 5
        and time[2] == ":"
        and time[:2].isascii()
        and time[:2].isdigit()
        and time[3:].isascii()
        and time[3:].isdigit(),
        "backup_time must be HH:MM",
    )
    hour, minute = int(time[:2]), int(time[3:])
    require(hour < 24 and minute < 60, "invalid backup time")
    options = dict(
        directory=path.parent / directory if directory is not None else None,
        retention=keep,
        daily=daily,
        daily_minute=hour * 60 + minute,
    )
    return (
        (path.parent / data["directory"]).resolve(),
        data.get("soul"),
        texts,
        interval,
        data.get("world", "mock"),
        options,
    )


def active(session):
    def report(event):
        if event["event_type"] == "RUN_ENDED":
            print(json.dumps(event, ensure_ascii=False), flush=True)

    session.individual.continuity.subscribe(report)
    p = session.perception
    print(
        json.dumps(
            dict(
                status="ACTIVE",
                self_id=session.individual.self_id,
                session_id=session.session_id,
                supported_operations=sorted(session.supported_operations),
                sequence=p.sequence,
                BodyHealth=p.get("BodyHealth").state.value,
                BodyHunger=p.get("BodyHunger").state.value,
            )
        ),
        flush=True,
    )


async def launch(root, interval, world, backup_options=None):
    loop = asyncio.get_running_loop()
    stop = asyncio.Event()
    operation = None
    session_id = None
    requested_from = None
    closing = False

    def shutdown():
        nonlocal closing
        closing = True
        stop.set()

    for sig in (signal.SIGINT, signal.SIGTERM):
        loop.add_signal_handler(sig, shutdown)

    def on_active(session):
        nonlocal session_id
        session_id = session.session_id
        active(session)

    async def manage(request):
        nonlocal operation, requested_from
        if request.keys() != {"op"}:
            return dict(status="REJECTED")
        op = request["op"]
        if op == "status":
            status = "STOPPING" if stop.is_set() else ("RUNNING" if session_id else "STARTING")
            return dict(
                status=status,
                session_id=session_id,
                last_operation=operation,
                previous_session=requested_from,
            )
        if op not in ("restart", "shutdown"):
            return dict(status="REJECTED")
        if stop.is_set():
            return dict(status="BUSY")
        if op == "restart" and session_id is None:
            return dict(status="REJECTED", reason="NOT_RUNNING")
        operation = op
        requested_from = session_id
        stop.set()
        return dict(status="ACCEPTED", session_id=session_id)

    with exclusive(root):
        async with endpoint(root / "launcher.sock", manage):
            while True:
                body = SurvivalWorld() if world == "mock_survival" else MockWorldBody()
                await start(
                    root,
                    MockBackend(),
                    body,
                    stop,
                    on_active,
                    interval=interval,
                    backup_options=backup_options,
                    locked=True,
                    control=runtime_window,
                )
                if operation != "restart" or closing:
                    break
                stop = asyncio.Event()
                session_id = None
                operation = "restarting"


def main():
    parser = argparse.ArgumentParser(prog="relay")
    parser.add_argument(
        "command", choices=("create", "start", "restore", "console"), default="start", nargs="?"
    )
    parser.add_argument("--config", type=Path, default=Path("relay.toml"))
    restore_modes = parser.add_mutually_exclusive_group()
    restore_modes.add_argument("--backup-from", type=Path)
    restore_modes.add_argument("--resume-restore", action="store_true")
    restore_modes.add_argument("--rollback-restore", action="store_true")
    parser.add_argument("--port", type=int, default=8765)
    args = parser.parse_args()
    try:
        creating = args.command == "create"
        root, soul, texts, interval, world, backup_options = config(args.config, creating)
        has_restore = bool(args.backup_from or args.resume_restore or args.rollback_restore)
        require(has_restore == (args.command == "restore"), "restore requires an explicit mode")
        if creating:
            print(json.dumps(dict(status="CREATED", self_id=create(root, soul, texts))))
        elif args.command == "restore":
            generation = restore_bundle(root, args.backup_from, rollback=args.rollback_restore)
            print(json.dumps(dict(status="RESTORED", generation=generation)))
        elif args.command == "console":
            from .console import serve_console

            require(1 <= args.port <= 65535, "invalid port")
            serve_console(root, args.config.resolve(), args.port)
        else:
            asyncio.run(launch(root, interval, world, backup_options))
    except (OSError, ValueError, sqlite3.Error, ExceptionGroup, ImportError) as exc:
        print(f"relay: {exc or type(exc).__name__}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
