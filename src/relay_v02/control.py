"""Local one-request JSON Lines windows for Launcher and Runtime."""

import asyncio
import json
import os
import stat
from contextlib import asynccontextmanager
from dataclasses import asdict
from pathlib import Path

from .persistence import joined_io

REQUEST_LIMIT = 4096
RESPONSE_LIMIT = 1024 * 1024
INSPECTIONS = {
    "overview",
    "perception",
    "cognition",
    "understanding",
    "timeline",
    "runtime",
    "soul",
    "memory",
}


@asynccontextmanager
async def endpoint(path, handler):
    if path.exists() or path.is_symlink():
        info = path.lstat()
        if not stat.S_ISSOCK(info.st_mode) or info.st_uid != os.getuid():
            raise ValueError(f"cannot replace {path.name}")
        path.unlink()
    connections = set()

    async def receive(reader, writer):
        task = asyncio.current_task()
        try:
            if len(connections) >= 8:
                writer.write(b'{"status":"BUSY"}\n')
                await writer.drain()
                return
            connections.add(task)
            try:
                async with asyncio.timeout(2):
                    raw = await reader.readline()
                    request = json.loads(raw)
                    if (
                        not raw.endswith(b"\n")
                        or len(raw) > REQUEST_LIMIT
                        or not isinstance(request, dict)
                    ):
                        raise ValueError("invalid request")
                    reply = await handler(request)
                    data = json.dumps(reply, ensure_ascii=False, allow_nan=False).encode() + b"\n"
                    if len(data) > RESPONSE_LIMIT:
                        data = b'{"status":"UNAVAILABLE","reason":"RESPONSE_LIMIT"}\n'
                    writer.write(data)
                    await writer.drain()
            except (ValueError, RecursionError):
                writer.write(b'{"status":"REJECTED","reason":"INVALID_REQUEST"}\n')
                await writer.drain()
            except (TimeoutError, ConnectionError):
                pass
        except OSError:
            pass
        finally:
            connections.discard(task)
            writer.close()
            try:
                await writer.wait_closed()
            except OSError:
                pass

    server = await asyncio.start_unix_server(receive, path=path, limit=REQUEST_LIMIT)
    try:
        os.chmod(path, 0o600)
        yield
    finally:
        server.close()
        await server.wait_closed()
        for task in tuple(connections):
            task.cancel()
        if connections:
            await asyncio.gather(*tuple(connections), return_exceptions=True)
        path.unlink(missing_ok=True)


async def ask(path, op, **params):
    async with asyncio.timeout(3):
        reader, writer = await asyncio.open_unix_connection(path, limit=RESPONSE_LIMIT)
        try:
            writer.write(json.dumps(dict(op=op, **params)).encode() + b"\n")
            await writer.drain()
            reply = json.loads(await reader.readline())
            if not isinstance(reply, dict):
                raise ValueError("invalid reply")
            return reply
        finally:
            writer.close()
            await writer.wait_closed()


def inspect(session, target, options):
    state = session.individual
    p = session.perception
    execution = session.execution
    cognition = execution.cognition
    history = state.continuity.history
    save = session.persistence.status()
    if target in ("overview", "runtime"):
        summary = dict(
            body=execution.capability.current(),
            active=list(execution.active()),
            goals=[asdict(goal) for goal in execution.capability.goals.values()],
            operations=sorted(session.supported_operations),
            perception_sequence=p.sequence,
            cognition=cognition.phase,
            save=save,
        )
        if target == "overview":
            summary["recent"] = history[-5:][::-1]
        return summary
    if target == "perception":
        pvals = execution.capability.current()
        return dict(sequence=p.sequence, current=pvals)
    if target == "cognition":
        latest = cognition.latest
        decision = (
            None
            if latest is None
            else {k: v for k, v in latest.items() if k != "prompt" or options.get("prompt") is True}
        )
        return dict(
            phase=cognition.phase,
            latest=decision,
            active=list(execution.active()),
            reflex_active=bool(session.reflex.running and not session.reflex.running.done()),
            goals=[asdict(goal) for goal in execution.capability.goals.values()],
        )
    if target == "timeline":
        after = options.get("after")
        first = history[0]["sequence"] if history else None
        gap = after is not None and first is not None and after < first - 1
        rows = (
            history[-50:]
            if gap or after is None
            else [e for e in history if e["sequence"] > after][:50]
        )
        return dict(events=rows, first_sequence=first, sequence=state.continuity.sequence, gap=gap)
    if target == "understanding":
        current = state.understanding
        return dict(
            revision=current.revision,
            entries=None if options.get("revision") == current.revision else current.entries[-100:],
        )
    if target == "soul":
        return dict(text=state.soul.text, version=state.soul.version)
    raise ValueError("unsupported inspection")


def _valid_inspection(target, request):
    extra = {"op", "target"}
    if target == "timeline":
        extra.add("after")
    if target == "understanding":
        extra.add("revision")
    if target == "cognition":
        extra.add("prompt")
    if target == "memory":
        extra.add("ref")
    return (
        set(request) <= extra
        and all(
            key not in request or type(request[key]) is int and request[key] >= 0
            for key in ("after", "revision")
        )
        and ("prompt" not in request or type(request["prompt"]) is bool)
    )


@asynccontextmanager
async def runtime_window(session, stop):
    async def handle(request):
        operation = request.get("op")
        meta = dict(self_id=session.individual.self_id, session_id=session.session_id)
        if operation == "status" and request.keys() == {"op"}:
            state = "STOPPING" if stop.is_set() else "RUNNING"
            return dict(meta, status=state, save=session.persistence.status())
        if operation in ("save", "backup") and request.keys() == {"op"}:
            return dict(meta, **session.persistence.accept(operation, stop.is_set()))
        target = request.get("target")
        if (
            operation == "inspect"
            and isinstance(target, str)
            and target in INSPECTIONS
            and _valid_inspection(target, request)
        ):
            if target == "memory":
                ref = request.get("ref")
                if not isinstance(ref, str) or not 1 <= len(ref) <= 128:
                    return {"status": "REJECTED"}
                obj = await joined_io(session.memory.inspect, ref)
                return dict(meta, status="OK" if obj is not None else "REFERENCE_MISSING", data=obj)
            return dict(meta, status="OK", data=inspect(session, target, request))
        return {"status": "REJECTED", "reason": "UNKNOWN_OPERATION"}

    async with endpoint(Path(session.individual.root) / "runtime.sock", handle):
        yield
