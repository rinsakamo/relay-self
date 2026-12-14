import argparse
import asyncio
import json
import signal
import sqlite3
import sys
import tomllib
from pathlib import Path

from .plugins import MockBackend, MockWorldBody, SurvivalWorld
from .runtime import start
from .state import nonempty, require
from .storage import create


def config(path, creating):
    data = tomllib.loads(path.read_text(encoding="utf-8"))
    require(
        data.keys() <= {"directory", "world", "backend", "soul", "initial_self", "save_seconds"},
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
    return (
        path.parent / data["directory"],
        data.get("soul"),
        texts,
        interval,
        data.get("world", "mock"),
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


async def launch(root, interval, world):
    loop = asyncio.get_running_loop()
    stop = asyncio.Event()
    for sig in (signal.SIGINT, signal.SIGTERM):
        loop.add_signal_handler(sig, stop.set)
    body = SurvivalWorld() if world == "mock_survival" else MockWorldBody()
    await start(root, MockBackend(), body, stop, active, interval=interval)


def main():
    parser = argparse.ArgumentParser(prog="relay")
    parser.add_argument("command", choices=("create", "start"), default="start", nargs="?")
    parser.add_argument("--config", type=Path, default=Path("relay.toml"))
    args = parser.parse_args()
    try:
        creating = args.command == "create"
        root, soul, texts, interval, world = config(args.config, creating)
        if creating:
            print(json.dumps(dict(status="CREATED", self_id=create(root, soul, texts))))
        else:
            asyncio.run(launch(root, interval, world))
    except (OSError, ValueError, sqlite3.Error, ExceptionGroup) as exc:
        print(f"relay: {exc or type(exc).__name__}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
