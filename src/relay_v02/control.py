"""Local one-request JSON Lines windows for Launcher and Runtime."""

import asyncio
import json
import os
import stat
from contextlib import asynccontextmanager
from pathlib import Path

from .memory import attributed_scope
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
    "home_history",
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


def _summary(detail):
    """Keep accepted references, not Understanding prose, in ordinary status."""
    if "dialogue_recent" in detail:
        detail={k:v for k,v in detail.items() if k!="dialogue_recent"}
    if "understanding_changes" not in detail:
        return detail

    def metadata(entry):
        if isinstance(entry, dict):
            return {k: v for k, v in entry.items() if k != "text"}
        return None

    changes = detail["understanding_changes"]
    if not isinstance(changes, list):
        return dict(detail, understanding_changes=None)
    return dict(
        detail,
        understanding_changes=[
            dict(op=c.get("op"), before=metadata(c.get("before")), after=metadata(c.get("after")))
            for c in changes if isinstance(c, dict)
        ],
    )


def dialogue_event_summary(event):
    # The new private dialogue history is cognition input/accepted evidence,
    # not a new raw text or speaker identity feed on routine Console IPC.
    if event["event_type"] == "RUN_ENDED" and "dialogue_recent" in event["payload"]:
        return dict(event,payload={k:v for k,v in event["payload"].items() if k!="dialogue_recent"})
    if event["event_type"] not in ("SPEECH_CONTACT_OBSERVED", "SPEECH_RESPONSE_OBSERVED", "SPEECH_SENT"):
        return event
    return dict(event, payload={k: event["payload"][k] for k in
                               ("speech_sequence", "frame_sequence", "relationship")
                               if k in event["payload"]})


def summary_event(event):
    if event["event_type"] != "RUN_ENDED" or "understanding_changes" not in event["payload"]:
        return dialogue_event_summary(event)
    return dict(event, payload=_summary(event["payload"]))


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
            active=[_summary(detail) for detail in execution.active()],
            goals=[goal.view() for goal in execution.capability.goals.values()],
            operations=sorted(execution.capability.operations),
            body_available=p.body_available,
            body_epoch=p.body_epoch,
            perception_sequence=p.sequence,
            cognition=cognition.phase,
            recognition=execution.recognition_diagnostics(),
            save=save,
        )
        if target == "overview":
            summary["recent"] = [summary_event(e) for e in reversed(history[-5:])]
        return summary
    if target == "perception":
        pvals = execution.capability.current()
        shelter = p.get("AtShelter")
        pvals["at_shelter"] = (
            shelter.state.value
            if p.body_available and shelter.frame is not None
            and shelter.frame.sequence == p.body_sequence
            else None
        )
        return dict(sequence=p.sequence, current=pvals)
    if target == "cognition":
        if options.get("prompt"):
            return cognition.inspected_input(options["prompt"])
        return dict(
            phase=cognition.phase,
            slot_busy=cognition.slot.locked(),
            results=[
                dict(
                    session_id=e["session_id"], sequence=e["sequence"], source=e["source"],
                    **{key: e["payload"][key] for key in (
                        "skill_id", "run_id", "parent_run_id", "identifier", "target",
                        "bound_target", "selected_target", "speech_event", "understanding_update",
                        "reply_purpose", "reply_epistemic", "reply_observation_count",
                        "outcome", "reason",
                    ) if key in e["payload"]},
                )
                for e in reversed(history[-20:]) if e["event_type"] == "RUN_ENDED"
            ][:5],
            latest=cognition.latest,
            latest_think=cognition.latest_think,
            wait_timeouts=cognition.wait_timeouts,
            active=[_summary(detail) for detail in execution.active()],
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
        return dict(events=[dialogue_event_summary(e) for e in rows], first_sequence=first,
                    sequence=state.continuity.sequence, gap=gap)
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
            if query and value in ("true", "false"):
                value = value == "true"
            if type(value) is not bool and not (
                type(value) is str and len(value) == 32
                and all(ch in "0123456789abcdef" for ch in value)
            ):
                raise ValueError("invalid inspection prompt reference")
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
            if target == "home_history":
                cap = session.execution.capability
                scope = attributed_scope(session.perception, cap.motive_scope())
                if scope is None:
                    return dict(meta, status="UNAVAILABLE", data=None)
                rows = await joined_io(session.memory.historical_beds, scope)
                if scope != attributed_scope(session.perception, cap.motive_scope()):
                    return dict(meta, status="UNAVAILABLE", data=None)
                return dict(meta, status="OK", data=[row.view() for row in rows])
            if target == "memory":
                obj = await joined_io(session.memory.inspect, options["ref"])
                return dict(meta, status="OK" if obj is not None else "REFERENCE_MISSING", data=obj)
            data = inspect(session, target, options)
            return dict(meta, status="UNAVAILABLE" if data is None else "OK", data=data)
        return {"status": "REJECTED", "reason": "UNKNOWN_OPERATION"}

    async with endpoint(Path(session.individual.root) / "runtime.sock", handle):
        yield
