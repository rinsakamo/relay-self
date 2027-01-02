"""Private bounded diagnostic for a newly created, chat-disabled relay_v02 trial."""

import asyncio
import dataclasses
import json
import os
import queue
import stat
import threading
import time
from collections import Counter
from contextlib import contextmanager
from contextvars import ContextVar
from pathlib import Path
from uuid import uuid4

_ACTIVE = ContextVar("relay_trial_trace", default=None)
_META = ContextVar("relay_trial_trace_metadata", default={})
_LIMIT = 64 * 1024 * 1024
_LONG_TRIAL_LIMIT = 768 * 1024 * 1024  # Explicit isolated diagnostic only.
_MAX_ROW = 2_500_000
_PATHS = frozenset(("/v1/chat/completions", "/apply-template", "/tokenize",
                    "/props", "/slots", "/v1/models"))
_POSTS = frozenset(("/v1/chat/completions", "/apply-template", "/tokenize"))
_REDACTED = frozenset(("speech", "authorization", "headers", "api_key", "cookie",
                       "credentials", "access_token", "refresh_token", "reasoning_content"))


def active():
    return _ACTIVE.get() is not None


def _json_type(value):
    if dataclasses.is_dataclass(value) and not isinstance(value, type):
        return {f.name: getattr(value, f.name) for f in dataclasses.fields(value)
                if f.name.lower() not in _REDACTED}
    if isinstance(value, (set, frozenset)):
        return sorted(value)
    raise TypeError("unsupported trace value")


class _Trace:
    """One bounded, non-authoritative sink. No producer waits on disk I/O."""

    def __init__(self, private_dir, *, max_bytes=_LIMIT):
        directory = os.open(private_dir, os.O_DIRECTORY | os.O_NOFOLLOW)
        try:
            mode = os.fstat(directory)
            if stat.S_IMODE(mode.st_mode) != 0o700 or mode.st_uid != os.getuid():
                raise ValueError("trace requires a 0700 owner-only trial directory")
            self.fd = os.open("api-trace.jsonl", os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW,
                              0o600, dir_fd=directory)
        finally:
            os.close(directory)
        self.limit = max_bytes
        self.queue = queue.Queue(maxsize=64)
        self.lock = threading.Lock()
        self.closing = threading.Event()
        self.error = None
        self.index = 0
        self.bytes = 0
        self.drops = Counter()
        self.trace_id = uuid4().hex
        self.privacy_blocked = False
        self._last_production_catalog = None
        self._production_catalog_revision = 0
        self.emit("trace.open", {"trace_id": self.trace_id, "format": 1, "max_bytes": self.limit})
        self.writer = threading.Thread(target=self._write, daemon=True, name="relay-private-trace")
        try:
            self.writer.start()
        except RuntimeError:
            os.close(self.fd)
            raise

    def _line(self, event, data):
        return (json.dumps(dict(index=self.index, t_ns=time.monotonic_ns(),
                                event=event, data=data),
                           ensure_ascii=False, allow_nan=False,
                           default=_json_type, separators=(",", ":")) + "\n").encode("utf-8")

    def emit(self, event, data, *, sensitive=False):
        with self.lock:
            if self.closing.is_set():
                return
            self.index += 1
            if self.error is not None:
                self.drops["io_error"] += 1
                return
            if self.privacy_blocked and sensitive:
                self.drops["unexpected_player_or_speech"] += 1
                return
            try:
                line = self._line(event, data)
                if len(line) > _MAX_ROW or self.bytes + len(line) > self.limit - 1024:
                    self.drops["file_or_row_limit"] += 1
                    return
                self.queue.put_nowait(line)
                self.bytes += len(line)
            except queue.Full:
                self.drops["backpressure"] += 1
            except (ValueError, TypeError, OverflowError, RecursionError):
                self.drops["encode_error"] += 1

    def block_private_input(self, sequence):
        with self.lock:
            first = not self.privacy_blocked
            self.privacy_blocked = True
        if first:
            self.emit("trace.privacy_blocked", {"sequence": sequence})

    def _write_all(self, line):
        view = memoryview(line)
        while view:
            written = os.write(self.fd, view)
            if not written:
                raise OSError("empty trace write")
            view = view[written:]

    def _write(self):
        try:
            while True:
                try:
                    line = self.queue.get(timeout=.05)
                except queue.Empty:
                    if not self.closing.is_set():
                        continue
                    break
                self._write_all(line)
            with self.lock:
                self.index += 1
                footer = self._line("trace.close", {
                    "complete": not self.drops and not self.privacy_blocked,
                    "dropped": sum(self.drops.values()), "drop_reasons": dict(self.drops),
                    "privacy_blocked": self.privacy_blocked,
                })
            self._write_all(footer)
        except OSError as exc:
            with self.lock:
                self.error = type(exc).__name__  # Never store a path or exception text.
        finally:
            os.close(self.fd)

    def close(self):
        with self.lock:
            self.closing.set()
        self.writer.join(timeout=2.0)
        return not self.writer.is_alive() and not self.error and not self.drops and not self.privacy_blocked


def emit(event, *, sensitive=False, **data):
    trace = _ACTIVE.get()
    if trace is not None:
        trace.emit(event, {**_META.get(), **data}, sensitive=sensitive)


@contextmanager
def scope(**data):
    token = _META.set({**_META.get(), **data}) if active() else None
    try:
        yield
    finally:
        if token is not None:
            _META.reset(token)


def frame_in(frame):
    trace = _ACTIVE.get()
    if trace is None:
        return
    if frame.speech or frame.observed_player_presence is True:
        trace.block_private_input(frame.sequence)
    catalog = frame.production_catalog
    if catalog is not None:
        # The immutable registry is static Body knowledge, not a per-frame fact.
        # Record its canonical rules once (not the internal lookup caches); subsequent
        # frame rows refer to that revision. A dropped definition makes the trace
        # incomplete, as it would for any other dropped diagnostic event.
        if trace._last_production_catalog is not catalog:
            trace._last_production_catalog = catalog
            trace._production_catalog_revision += 1
            emit("perception.production_catalog", revision=trace._production_catalog_revision,
                 sequence=frame.sequence, rules=catalog.rules, sensitive=True)
        projected = _json_type(frame)
        projected["production_catalog"] = {"revision": trace._production_catalog_revision}
        frame_data = projected
    else:
        frame_data = frame
    emit("perception.input", frame=frame_data, sequence=frame.sequence, sensitive=True)


def http_request(path, wire):
    if not active() or path not in _PATHS:
        return None
    ident = uuid4().hex
    emit("http.attempt", http_id=ident, method="GET" if wire is None else "POST", path=path,
         body_utf8=None if wire is None else wire.decode("utf-8"), sensitive=True)
    return ident


def http_written(ident, path, wire):
    if ident is not None:
        emit("http.written", http_id=ident, path=path, method="GET" if wire is None else "POST")


def http_response(ident, path, status, value=None):
    if ident is None:
        return
    method = "POST" if path in _POSTS else "GET"
    if not isinstance(value, dict):
        emit("http.response", http_id=ident, path=path, method=method, status=status,
             json_object=False if value is not None else None)
        return
    result = {}
    finish = None
    if path == "/apply-template":
        result = {"prompt": value.get("prompt")}
    elif path == "/tokenize":
        result = {"tokens": value.get("tokens")}
    elif path == "/v1/chat/completions":
        choices = value.get("choices", [])
        if isinstance(choices, list):
            result["choices"] = [
                {
                    "index": c.get("index"), "finish_reason": c.get("finish_reason"),
                    "content": (c["message"].get("content")
                                if isinstance(c.get("message"), dict) else None),
                    "excluded_fields_present": (
                        sorted(set(c["message"]) & {"reasoning", "reasoning_content", "tool_calls",
                                                    "function_call", "refusal"})
                        if isinstance(c.get("message"), dict) else []
                    ),
                }
                for c in choices if isinstance(c, dict)
            ]
            if len(result["choices"]) == 1:
                finish = result["choices"][0]["finish_reason"]
        result["model"] = value.get("model")
        usage = value.get("usage")
        if isinstance(usage, dict):
            result["usage"] = {k: usage.get(k) for k in
                               ("prompt_tokens", "completion_tokens", "total_tokens")}
        timings = value.get("timings")
        if isinstance(timings, dict):
            # Only the bounded numeric fields needed for cache accounting.
            result["timings"] = {k: timings[k] for k in
                                 ("cache_n", "prompt_n", "predicted_n", "prompt_ms", "predicted_ms")
                                 if type(timings.get(k)) in (int, float)}
    else:
        # Readiness responses can carry machine paths, slot prompts or unrelated metadata.
        emit("http.response", http_id=ident, path=path, method=method,
             status=status, management_body_excluded=True)
        return
    emit("http.response", http_id=ident, path=path, method=method, status=status,
         finish_reason=finish, application_result=result, sensitive=True)



class PendingEvent(asyncio.Event):
    # Observe the existing pending edge without raw targets, extra evaluation or wake.
    def __init__(self):
        super().__init__()
        self.last_reason = None
        self.reasons = Counter()

    def set(self, reason="REQUESTED"):
        if not self.is_set():
            self.last_reason = reason
            self.reasons[reason] += 1
            emit("execution.pending", pending=True, reason=reason)
        super().set()

    def clear(self):
        if self.is_set():
            emit("execution.pending", pending=False)
        super().clear()


async def start_traced_trial(directory, prepare, stop, on_active, *,
                             isolated_local_fixture=False, trace_max_bytes=_LIMIT, **runtime_options):
    """Owner kit only: new private Self and chat-off loopback WorldBody; never resumes a Self.

    prepare(root, self_id) -> (LlamaBackend, LiveBody|MockWorldBody).
    The trusted supervisor still owns Paper, network isolation, timebox and teardown.
    Returns whether the log drained without gaps, not whether the game or trial passed.
    The trusted supervisor may explicitly request a larger, finite trace budget
    for a longer isolated diagnostic. This does not change the model budget,
    runtime, overflow policy, privacy scope, or ordinary 64 MiB default.

    """
    from adapters.mineflayer.v02_live import LiveBody

    from .llama_backend import LlamaBackend
    from .plugins import MockWorldBody
    from .runtime import start
    from .storage import create

    if isolated_local_fixture is not True or "control" in runtime_options or "locked" in runtime_options:
        raise ValueError("diagnostic requires the fresh isolated trial and no Console/control")
    if type(trace_max_bytes) is not int or not _LIMIT <= trace_max_bytes <= _LONG_TRIAL_LIMIT:
        raise ValueError("trace budget must be within 64 to 768 MiB")
    if active():
        raise ValueError("cannot nest trial capture")
    directory = Path(directory)
    directory.mkdir(mode=0o700, exist_ok=False)
    trace = _Trace(directory, max_bytes=trace_max_bytes)
    token = _ACTIVE.set(trace)
    result = False
    try:
        root = directory / "self"
        identity = create(root, "安全を優先しつつ、新しい物を観察する。", ["ここは新しい隔離試験World。"])
        backend, world = prepare(root, identity)
        allowed_world = (
            type(world) is MockWorldBody
            or (isinstance(world, LiveBody) and world.config.host == "127.0.0.1"
                and world.config.port != 25565 and world.config.chat == "off")
        )
        if not isinstance(backend, LlamaBackend) or not allowed_world:
            raise ValueError("trace permits only llama.cpp loopback and a chat-off isolated body")
        emit("runtime.prepare", session_scope="new_self")
        await start(root, backend, world, stop, on_active, **runtime_options)
    except (Exception, asyncio.CancelledError) as exc:
        emit("runtime.finished", status="ERROR", error_type=type(exc).__name__)
        raise
    else:
        emit("runtime.finished", status="RETURNED")
    finally:
        _ACTIVE.reset(token)
        result = await asyncio.to_thread(trace.close)
    return result
