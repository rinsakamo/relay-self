"""Private AITuberKit v2.85.0 / external-linkage v2 World Body.

The ASGI surface is an adapter, not a second conversational agent. No
platform account, renderer source, audio model or external service is here.
Only one local renderer and one request are admitted at a time.
"""
import asyncio
import json
import re
import socket
from contextlib import nullcontext
from dataclasses import dataclass, field
from datetime import UTC, datetime
from time import time_ns
from uuid import uuid4

from .chat import Speech, valid_text
from .disclosure import SharedContext
from .perception import Frame, State
from .plugins import (
    BodyTransportLost,
    ChatPlaybackPolicy,
    ChatReceipt,
    PresentationReceipt,
    Receipt,
)
from .shared_reply import validate_chat_expressions
from .state import require, valid_id

_MAX_MESSAGE = 16384
_MAX_REQUESTS = 4096
_CAPABILITIES = frozenset({
    "ack", "ping", "pong", "chat.message", "chat.start", "chat.delta", "chat.done",
    "chat.error", "control.cancel", "character.message.received", "character.message.rendered",
    "character.speech.start", "character.speech.done", "character.speech.error",
    "character.response.done",
})
_TOKEN = re.compile(r"[a-zA-Z0-9_.-]{1,128}")
_NONCE = re.compile(r"[a-zA-Z0-9_-]{32,128}")
_ORIGIN = re.compile(r"http://(?:localhost|127\.0\.0\.1):([0-9]{1,5})")


def _uuid(value):
    try:
        return valid_id(value)
    except (TypeError, ValueError):
        return False


def _wire_id(value):
    return type(value) is str and _TOKEN.fullmatch(value) is not None


def _unique_object(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValueError("ambiguous renderer envelope")
        result[key] = value
    return result


@dataclass(frozen=True)
class AituberStartup:
    world_id: str
    self_id: str
    soul_version: str
    nonce: str = field(repr=False)
    origin: str = "http://localhost:3000"
    port: int = 8000
    experience_refs: tuple = ()
    chat_expressions: tuple = ()

    def __post_init__(self):
        require(_wire_id(self.world_id) and _uuid(self.self_id), "invalid private presentation identity")
        require(type(self.nonce) is str and _NONCE.fullmatch(self.nonce) is not None,
                "private renderer requires a random path nonce")
        origin = _ORIGIN.fullmatch(self.origin) if type(self.origin) is str else None
        require(origin is not None and 1 <= int(origin[1]) <= 65535, "private renderer requires loopback Origin")
        require(type(self.port) is int and 1 <= self.port <= 65535, "invalid private presentation port")
        SharedContext(self.self_id, self.soul_version, self.experience_refs)
        validate_chat_expressions(self.chat_expressions)

    @classmethod
    def from_config(cls, data):
        require(type(data) is dict
                and {"world_id", "self_id", "soul_version", "nonce"} <= data.keys()
                <= {"world_id", "self_id", "soul_version", "nonce", "origin", "port", "experience_refs", "chat_expressions"},
                "invalid private presentation configuration")
        refs = data.get("experience_refs", [])
        require(type(refs) is list and all(type(row) is list for row in refs), "invalid experience references")
        expressions = data.get("chat_expressions", [])
        require(type(expressions) is list, "invalid presentation expressions")
        return cls(**{key: value for key, value in data.items() if key not in ("experience_refs", "chat_expressions")},
                   experience_refs=tuple(tuple(row) for row in refs), chat_expressions=tuple(expressions))

    def body(self):
        disclosure = SharedContext(self.self_id, self.soul_version, self.experience_refs)
        return AituberWorld(self.world_id, disclosure, nonce=self.nonce, origin=self.origin, port=self.port,
                            chat_expressions=self.chat_expressions)


@dataclass
class _Offer:
    request: str
    speech: Speech
    result: asyncio.Future
    deadline: asyncio.Task | None = None
    dispatched: bool = False
    generation_started: bool = False
    generation_closing: bool = False
    generation_done: bool = False
    terminal_count: int | None = None
    text: str | None = None
    rendered: bool = False
    expression: str | None = None
    expression_reported: bool = False
    started: set[str] = field(default_factory=set)
    completed: set[str] = field(default_factory=set)


class AituberWorld:
    """Existing CHAT / Scope boundary plus correlated renderer lifecycle.

    The room is anonymous; client supplied names/metadata are deliberately not
    viewer identities. On unconfirmed output the Body quarantines, never
    reissues speech, and cannot authorize automatic reactivation.
    """

    serialized_operations = frozenset({"CHAT"})

    def __init__(self, world_id, disclosure, *, nonce, origin="http://localhost:3000",
                 port=None, playback_policy=None, offer_seconds=60, chat_expressions=()):
        require(type(disclosure) is SharedContext and disclosure.relationship_scope is None,
                "renderer protocol has no stable viewer identity")
        settings = AituberStartup(world_id, disclosure.self_id, disclosure.soul_version,
                                  nonce, origin, port if port is not None else 8000,
                                  disclosure.experience_refs, chat_expressions)
        self.disclosure = disclosure
        self.chat_expressions = settings.chat_expressions
        self.route = "private-renderer:" + world_id
        self._path = "/ws/" + settings.nonce
        self._origin = settings.origin.encode()
        self._port = port
        self.chat_playback = playback_policy or ChatPlaybackPolicy(120)
        require(type(self.chat_playback) is ChatPlaybackPolicy, "invalid presentation policy")
        require(type(offer_seconds) in (float, int) and 0 < offer_seconds <= 120, "invalid offer bound")
        self._offer_seconds = offer_seconds
        self.identity = None
        self.connected = False
        self._used = False
        self._unsafe = False
        self._peer_claimed = False
        self._peer_session = None
        self._wire_session = uuid4().hex
        self._sender = None
        self._send_lock = asyncio.Lock()
        self._ready = asyncio.Event()
        self._lost = asyncio.Event()
        self._frames = asyncio.Queue(maxsize=4)
        self._sequence = 0
        self._seen = set()
        self._pending = None
        self._closing = None
        self._expiry_tasks = set()
        self._retirement_tasks = set()
        self._peer_task = None
        self._server = self._server_task = self._socket = None

    @property
    def restart_safe(self):
        return (not self.connected and not self._unsafe and self._sender is None
                and self._closing is None and not self._retirement_tasks
                and (self._server_task is None or self._server_task.done()))

    @property
    def playback_unconfirmed(self):
        return self._unsafe

    async def connect(self, self_id, session_id):
        require(not self._used and self_id == self.disclosure.self_id and _uuid(session_id),
                "invalid private presentation session")
        self._used = True
        self.identity = self_id, session_id
        if self._port is not None:
            await self._start_server()
        # Runtime owns startup deadline. No ready observation before hello.
        await self._ready.wait()
        if not self.connected:
            raise BodyTransportLost("private renderer did not become ready")
        return frozenset({"CHAT"})

    async def _start_server(self):
        # Optional dependency; the CPU ASGI contract tests need no server package.
        import uvicorn

        class Server(uvicorn.Server):
            def capture_signals(self):
                return nullcontext()  # The existing launcher owns signals.

        import importlib.util
        if importlib.util.find_spec("websockets") is None:
            raise ImportError("install relay-self[aituber] for a real local WebSocket listener")
        sock = socket.socket()
        self._socket = sock
        try:
            sock.bind(("127.0.0.1", self._port))
            sock.listen()
            sock.setblocking(False)
            self._server = Server(uvicorn.Config(
                self, host="127.0.0.1", port=self._port, ws="websockets",
                access_log=False, log_level="warning", lifespan="off",
                ws_max_size=_MAX_MESSAGE, ws_max_queue=8, timeout_graceful_shutdown=2,
            ))
            self._server_task = asyncio.create_task(self._server.serve(sockets=[sock]))
            self._server_task.add_done_callback(lambda _: self._transport_lost())
        except BaseException:
            sock.close()
            raise

    def _transport_lost(self):
        if self._pending is not None:
            offer = self._pending
            self._unsafe |= offer.dispatched
            self._retire(offer, "UNKNOWN" if offer.dispatched else "REJECTED")
        self.connected = False
        self._lost.set()
        self._ready.set()
        self._closing = None

    def _publish(self, *, percepts=(), speech=()):
        if not self.connected:
            raise BodyTransportLost("renderer disconnected")
        self._sequence += 1
        self._frames.put_nowait(Frame(*self.identity, self._sequence, time_ns() // 1_000_000,
                                      percepts, speech=speech))

    async def observe(self):
        if self._lost.is_set():
            raise BodyTransportLost("private renderer disconnected")
        received = asyncio.create_task(self._frames.get())
        lost = asyncio.create_task(self._lost.wait())
        try:
            await asyncio.wait((received, lost), return_when=asyncio.FIRST_COMPLETED)
            if self._lost.is_set():
                raise BodyTransportLost("private renderer disconnected")
            return received.result()
        finally:
            for wait in (received, lost):
                if not wait.done():
                    wait.cancel()
            await asyncio.gather(received, lost, return_exceptions=True)

    async def operate(self, operation, target, ref):
        return Receipt(ref, None, "REJECTED" if self.connected and (
            ref.self_id, ref.session_id) == self.identity else "STALE")

    async def _emit(self, kind, payload, request=None):
        sender = self._sender
        if sender is None:
            raise BodyTransportLost("private renderer unavailable")
        event = {"version": "2", "id": "msg_" + uuid4().hex, "type": kind,
                 "sessionId": self._peer_session or self._wire_session,
                 "timestamp": datetime.now(UTC).isoformat(), "payload": payload}
        if request is not None:
            event["requestId"] = request
        async with self._send_lock:
            if self._sender is not sender:
                raise BodyTransportLost("private renderer unavailable")
            async with asyncio.timeout(2):
                await sender({"type": "websocket.send", "text": json.dumps(event, ensure_ascii=False)})

    async def _ack(self, event):
        await self._emit("ack", {"requestId": event["id"], "type": event["type"],
                                 "status": "ok"}, event["id"])

    def _retire(self, offer, outcome):
        if self._pending is offer:
            self._pending = None
        if offer.deadline is not None and offer.deadline is not asyncio.current_task():
            offer.deadline.cancel()
        if not offer.result.done():
            offer.result.set_result(outcome)

    def _matches(self, offer, binding, ref=None):
        return (self.connected and offer is not None
                and self._pending is offer and binding.session_id == self.identity[1]
                and binding.speech == offer.speech
                and (ref is None or ((ref.self_id, ref.session_id) == self.identity
                                     and _uuid(ref.run_id) and _uuid(ref.request_id))))

    def _begin_silent(self, offer, *, outcome="REJECTED"):
        if self._pending is not offer:
            return False
        # Retire speech authority immediately, but reserve the one renderer
        # request until its empty terminal has actually left the socket.
        self._closing = offer
        self._retire(offer, outcome)
        return True

    async def _finish_silent(self, offer, *, cancelled=False, error=None):
        try:
            if error:
                await self._emit("chat.error", {"requestId": offer.request, "code": error,
                                               "message": ""}, offer.request)
            else:
                if not offer.generation_started:
                    await self._emit("chat.start", {"text": "", "role": "assistant"}, offer.request)
                await self._emit("chat.done", {"requestId": offer.request, "text": "",
                                              "cancelled": cancelled}, offer.request)
        except (OSError, RuntimeError, TimeoutError):
            self._transport_lost()
        finally:
            if self._closing is offer:
                self._closing = None

    def _schedule_silent(self, offer, *, cancelled=False):
        if not self._begin_silent(offer):
            return False
        task = asyncio.create_task(self._finish_silent(offer, cancelled=cancelled))
        self._retirement_tasks.add(task)
        task.add_done_callback(self._retirement_tasks.discard)
        return True

    def decline_chat(self, binding):
        """Retire exact unspoken input; Body owns its bounded wire terminal."""
        offer = self._pending
        if not self._matches(offer, binding) or offer.dispatched:
            return False
        return self._schedule_silent(offer)

    async def _expire(self, offer):
        try:
            await asyncio.sleep(self._offer_seconds)
            if not offer.dispatched and self._begin_silent(offer):
                await self._finish_silent(offer, error="NO_RESPONSE")
        except asyncio.CancelledError:
            pass

    async def send_chat(self, binding, text, ref, *, expression=None):
        offer = self._pending
        if (self._unsafe or not self._matches(offer, binding, ref) or offer.dispatched
                or not valid_text(text)
                or (expression is not None and (type(expression) is not str or expression not in self.chat_expressions))):
            return ChatReceipt(ref, binding, "REJECTED")
        try:
            offer.generation_started = True
            await self._emit("chat.start", {"requestId": offer.request, "text": ""},
                             offer.request)
            if self._pending is not offer:
                return ChatReceipt(ref, binding, "REJECTED")
            offer.deadline.cancel()
            # A send failure after this exact boundary is not evidence that
            # nothing played. No metadata, prompt or owner audit crosses it.
            offer.text = text
            offer.expression = expression
            offer.dispatched = True
            await self._emit("chat.delta", {"text": text, "role": "assistant",
                                            **({"emotion": expression} if expression is not None else {})},
                             offer.request)
            if self._pending is not offer:
                return ChatReceipt(ref, binding, "UNKNOWN")
            # A terminal arriving during the actual generation-end write is
            # only a pending proof until that write returns.
            offer.generation_closing = True
            await self._emit("chat.done", {"requestId": offer.request, "cancelled": False}, offer.request)
            offer.generation_done = True
            if offer.terminal_count is not None and self._pending is offer:
                self._finish_reported(offer, offer.terminal_count)
            async with asyncio.timeout(self.chat_playback.timeout_seconds - 1):
                result = await asyncio.shield(offer.result)
            if result == "LIFECYCLE":
                # AITuberKit emits speech.done also on disposal/synthesis failure.
                # Its reported terminal retires the presentation, not acoustic success.
                return PresentationReceipt(ref, binding, "UNKNOWN", len(offer.completed), offer.rendered,
                                           expression_reported=offer.expression_reported if expression is not None else None)
            return ChatReceipt(ref, binding, result)
        except asyncio.CancelledError:
            self._unsafe |= offer.dispatched
            if self._pending is offer:
                if offer.dispatched:
                    self._retire(offer, "UNKNOWN")
                else:
                    self._schedule_silent(offer, cancelled=True)
            raise
        except (OSError, RuntimeError, TimeoutError):
            self._unsafe |= offer.dispatched
            self._retire(offer, "UNKNOWN" if offer.dispatched else "REJECTED")
            if not offer.dispatched:
                self._transport_lost()
            return ChatReceipt(ref, binding, "UNKNOWN" if offer.dispatched else "REJECTED")

    def _request_for(self, event, payload):
        offer = self._pending
        request = event.get("requestId", payload.get("requestId"))
        if (offer is None or request != offer.request
                or ("requestId" in payload and payload["requestId"] != request)):
            return None
        return offer

    def _finish_reported(self, offer, count):
        if (offer.generation_done and type(count) is int and count == 1
                and count == len(offer.started) == len(offer.completed)
                and offer.completed == offer.started):
            self._retire(offer, "LIFECYCLE")
        else:
            # A zero-segment generation end or mismatched proof does not
            # establish completion for the actual sent utterance.
            self._unsafe = True
            self._retire(offer, "UNKNOWN")

    async def _event(self, event):
        if (type(event) is not dict or event.get("version") != "2"
                or not _wire_id(event.get("id")) or type(event.get("payload")) is not dict
                or not _wire_id(event.get("sessionId")) or not _wire_id(event.get("type"))):
            raise ValueError("invalid private renderer envelope")
        kind, payload = event.get("type"), event["payload"]
        if self._peer_session is None:
            capabilities = payload.get("capabilities")
            if (kind != "session.hello" or payload.get("protocolVersion") != "2"
                    or type(capabilities) is not list
                    or any(type(capability) is not str for capability in capabilities)
                    or not _CAPABILITIES <= set(capabilities)):
                raise ValueError("renderer v2 lifecycle capabilities required")
            self._peer_session = event["sessionId"]
            await self._ack(event)
            if self._lost.is_set():
                return
            self.connected = True
            self._publish(percepts=(State("InterfaceReady", 1),))
            self._ready.set()
            return
        if event["sessionId"] != self._peer_session:
            return  # Never rebind a live socket to a claimed old/new session.
        if kind == "ping":
            await self._ack(event)
            await self._emit("pong", {"requestId": event["id"]}, event["id"])
        elif kind == "chat.message":
            request = event["id"]
            if request in self._seen:
                await self._ack(event)
                return
            if len(self._seen) >= _MAX_REQUESTS:
                raise ValueError("private renderer session request limit")
            self._seen.add(request)
            await self._ack(event)
            text = payload.get("text")
            busy = self._pending is not None or self._closing is not None or self._frames.full()
            if self._unsafe or busy or not valid_text(text) or payload.get("image"):
                code = "PLAYBACK_UNCONFIRMED" if self._unsafe else ("BUSY" if busy else "INVALID_TEXT")
                await self._emit("chat.error", {"requestId": request, "code": code,
                                               "message": ""}, request)
                return
            speech = Speech(self._sequence + 1, text, None, self.route)
            offer = _Offer(request, speech, asyncio.get_running_loop().create_future())
            self._pending = offer
            offer.deadline = asyncio.create_task(self._expire(offer))
            self._expiry_tasks.add(offer.deadline)
            offer.deadline.add_done_callback(self._expiry_tasks.discard)
            # Ack precedes the actual Perception; neither ack nor request text
            # can constitute a speech or a viewer reaction.
            if self._pending is offer:
                self._publish(speech=(speech,))
        elif kind == "control.cancel":
            offer = self._request_for(event, payload)
            # Retire before awaiting ACK: a concurrent L2 must not emit text
            # after cancellation was observed at this receiver.
            if offer is not None:
                self._unsafe |= offer.dispatched
                self._begin_silent(offer, outcome="UNKNOWN" if offer.dispatched else "REJECTED")
            await self._ack(event)
            if offer is not None:
                await self._finish_silent(offer, cancelled=True)
        elif kind in {"character.message.received", "character.message.rendered",
                      "character.speech.start", "character.speech.done",
                      "character.speech.error", "character.response.done"}:
            await self._ack(event)
            offer = self._request_for(event, payload)
            if offer is None or not offer.dispatched:
                return
            if kind == "character.message.rendered":
                if payload.get("text") == offer.text and payload.get("role") == "assistant":
                    offer.rendered = True
                    if offer.expression is not None:
                        offer.expression_reported |= payload.get("emotion") == offer.expression
            elif kind in {"character.speech.start", "character.speech.done"}:
                segment = payload.get("speechSegmentId")
                if not _wire_id(segment) or payload.get("text") != offer.text:
                    return
                if kind == "character.speech.start":
                    if offer.started and segment not in offer.started:
                        # One utterance was sent; a second incarnation is
                        # not the same renderer output. Bound evidence too.
                        self._unsafe = True
                        self._retire(offer, "UNKNOWN")
                    else:
                        offer.started.add(segment)
                elif segment in offer.started:
                    offer.completed.add(segment)
            elif kind == "character.speech.error":
                self._unsafe = True
                self._retire(offer, "UNKNOWN")
            elif kind == "character.response.done":
                count = payload.get("speechSegmentCount")
                if offer.generation_closing and not offer.generation_done and type(count) is int:
                    if offer.terminal_count is None:
                        offer.terminal_count = count
                    else:
                        self._unsafe = True
                        self._retire(offer, "UNKNOWN")
                else:
                    self._finish_reported(offer, count)

    async def __call__(self, scope, receive, send):
        if scope["type"] == "http":
            await send({"type": "http.response.start", "status": 404, "headers": []})
            await send({"type": "http.response.body", "body": b""})
            return
        if scope["type"] != "websocket":
            raise ValueError("only private websocket supported")
        event = await receive()
        origins = [value for name, value in scope.get("headers", []) if name.lower() == b"origin"]
        if (event["type"] != "websocket.connect" or self.identity is None
                or self._peer_claimed or self._lost.is_set()
                or scope.get("path") != self._path or scope.get("query_string", b"")
                or origins != [self._origin]):
            await send({"type": "websocket.close", "code": 1008})
            return
        self._peer_claimed = True
        self._peer_task = asyncio.current_task()
        self._sender = send
        try:
            await send({"type": "websocket.accept"})
            await self._emit("session.ready", {"protocolVersion": "2",
                                             "capabilities": sorted(_CAPABILITIES)})
            while not self._lost.is_set():
                event = await receive()
                if event["type"] == "websocket.disconnect":
                    break
                text = event.get("text")
                if type(text) is not str or len(text.encode("utf-8")) > _MAX_MESSAGE:
                    raise ValueError("invalid private renderer frame")
                await self._event(json.loads(text, object_pairs_hook=_unique_object))
        except (ValueError, RuntimeError, OSError, RecursionError, UnicodeError, asyncio.QueueFull):
            try:
                await send({"type": "websocket.close", "code": 1008})
            except (OSError, RuntimeError):
                pass
        finally:
            self._sender = None
            self._peer_task = None
            self._transport_lost()

    async def close(self):
        self._transport_lost()
        task = self._peer_task
        if task is not None and task is not asyncio.current_task():
            if self._sender is not None:
                try:
                    async with asyncio.timeout(2):
                        async with self._send_lock:
                            if self._sender is not None:
                                await self._sender({"type": "websocket.close", "code": 1000})
                except (OSError, RuntimeError, TimeoutError):
                    pass
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)
        if self._expiry_tasks or self._retirement_tasks:
            tasks = tuple(self._expiry_tasks | self._retirement_tasks)
            for pending in tasks:
                pending.cancel()
            await asyncio.gather(*tasks, return_exceptions=True)
        if self._server is not None:
            self._server.should_exit = True
        if self._server_task is not None:
            await asyncio.gather(self._server_task, return_exceptions=True)
        if self._socket is not None:
            self._socket.close()
