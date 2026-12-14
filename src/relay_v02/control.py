"""Local one-request JSON Lines windows for Launcher and Runtime."""

import asyncio
import json
import os
import stat
from contextlib import asynccontextmanager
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


def _unique_fields(pairs):
    result = dict(pairs)
    if len(result) != len(pairs):
        raise ValueError("duplicate request field")
    return result


def decode_request(raw):
    if not raw.endswith(b"\n") or len(raw) > REQUEST_LIMIT:
        raise ValueError("invalid request frame")
    request = json.loads(raw, object_pairs_hook=_unique_fields)
    if not isinstance(request, dict):
        raise ValueError("invalid request")
    return request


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
                    request = decode_request(raw)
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
            goals=[goal.view() for goal in execution.capability.goals.values()],
            operations=sorted(execution.capability.operations),
            body_available=p.body_available,
            body_epoch=p.body_epoch,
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
            latest_think=cognition.latest_think,
            wait_timeouts=cognition.wait_timeouts,
            active=list(execution.active()),
            reflex_active=bool(session.reflex.running and not session.reflex.running.done()),
            goals=[goal.view() for goal in execution.capability.goals.values()],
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


_OPTIONS = {
    "timeline": "after",
    "understanding": "revision",
    "cognition": "prompt",
    "memory": "ref",
}


def inspection_options(target, pairs, *, query=False):
    """Canonically validate inspection options from HTTP or decoded JSON."""
    field = _OPTIONS.get(target)
    options = {}
    for key, value in pairs:
        if key != field or key in options:
            raise ValueError("unexpected or duplicate inspection option")
        if key in ("after", "revision"):
            if query:
                if not 1 <= len(value) <= 16 or not value.isascii() or not value.isdecimal():
                    raise ValueError("invalid inspection cursor")
                value = int(value)
            if type(value) is not int or not 0 <= value < 10**16:
                raise ValueError("invalid inspection cursor")
        elif key == "prompt":
            if query:
                if value not in ("true", "false"):
                    raise ValueError("invalid inspection prompt flag")
                value = value == "true"
            if type(value) is not bool:
                raise ValueError("invalid inspection prompt flag")
        elif key == "ref":
            if not isinstance(value, str) or not 1 <= len(value) <= 128:
                raise ValueError("invalid inspection reference")
        options[key] = value
    if target == "memory" and "ref" not in options:
        raise ValueError("missing inspection reference")
    return options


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
        if operation == "inspect" and isinstance(target, str) and target in INSPECTIONS:
            try:
                options = inspection_options(
                    target, ((k, v) for k, v in request.items() if k not in ("op", "target"))
                )
            except ValueError:
                return {"status": "REJECTED"}
            if target == "memory":
                obj = await joined_io(session.memory.inspect, options["ref"])
                return dict(meta, status="OK" if obj is not None else "REFERENCE_MISSING", data=obj)
            return dict(meta, status="OK", data=inspect(session, target, options))
        return {"status": "REJECTED", "reason": "UNKNOWN_OPERATION"}

    async with endpoint(Path(session.individual.root) / "runtime.sock", handle):
        yield
