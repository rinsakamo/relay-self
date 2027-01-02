"""Stage E0 private in-process text World Body. No real service or transport."""
import asyncio
import re
from collections import OrderedDict
from dataclasses import dataclass
from time import time_ns

from .chat import Speech, valid_text
from .disclosure import SharedContext
from .perception import Frame, State
from .plugins import ChatReceipt, Receipt, Ref
from .state import valid_id

_MAX_PENDING = 64
_MAX_HISTORY = 128
_TOKEN = re.compile(r"[a-zA-Z0-9_.-]{1,64}")


@dataclass(frozen=True)
class MockBroadcastOutput:
    ref: Ref
    route: str
    response_to: int | None
    text: str
    expression: str | None = None


class MockBroadcastWorld:
    """Only CHAT is offered. Viewer identities are adapter IDs, not names/text.

    New connections retire every prior binding. Output records demonstrate
    delivery to this in-process audience, never audience approval.
    """

    route_prefix = "mock-broadcast"

    def __init__(self, world_id: str, disclosure: SharedContext):
        if type(world_id) is not str or _TOKEN.fullmatch(world_id) is None:
            raise ValueError("invalid mock world identity")
        if type(disclosure) is not SharedContext:
            raise ValueError("explicit shared context grant required")
        self.disclosure = disclosure
        self.route = f"{self.route_prefix}:{world_id}"
        if disclosure.relationship_scope is not None and disclosure.relationship_scope != self.route:
            raise ValueError("relationship grant does not match broadcast route")
        self.connected = False
        self.identity = None
        self.frames = asyncio.Queue(maxsize=_MAX_PENDING)
        self._inputs = OrderedDict()
        self._outputs = OrderedDict()
        self._requests = set()
        self._sessions = set()
        self._sequence = 0

    @property
    def restart_safe(self):
        return not self.connected

    @property
    def sent(self):
        return tuple(self._outputs.values())

    async def connect(self, self_id, session_id):
        if (self.connected or self_id != self.disclosure.self_id
                or not valid_id(session_id) or session_id in self._sessions):
            raise ValueError("invalid broadcast connection")
        self.identity = self_id, session_id
        self._sessions.add(session_id)
        self.frames = asyncio.Queue(maxsize=_MAX_PENDING)
        self._inputs.clear()
        self._outputs.clear()
        self._requests.clear()
        self._sequence = 0
        self.connected = True
        self._publish(percepts=(State("InterfaceReady", 1),))
        return frozenset({"CHAT"})

    def _publish(self, *, percepts=(), speech=()):
        if not self.connected:
            raise ConnectionError("broadcast disconnected")
        sequence = self._sequence + 1
        self.frames.put_nowait(Frame(
            *self.identity, sequence, time_ns() // 1_000_000, percepts, speech=speech,
        ))
        self._sequence = sequence
        return sequence

    def comment(self, viewer_id: str, text: str, *, response_to: str | None = None,
                reaction: str | None = None):
        """Inject an observed synthetic comment; no interpretation of its text."""
        if type(viewer_id) is not str or _TOKEN.fullmatch(viewer_id) is None or not valid_text(text):
            raise ValueError("invalid mock viewer/comment")
        if response_to is not None and response_to not in self._outputs:
            raise ValueError("response does not refer to a delivered current-session message")
        speaker = self.route + ":" + viewer_id
        speech = Speech(self._sequence + 1, text, speaker, self.route, response_to=response_to, reaction=reaction)
        seq = self._publish(speech=(speech,))
        self._inputs[seq] = speech
        while len(self._inputs) > _MAX_HISTORY:
            self._inputs.popitem(last=False)
        return seq

    async def observe(self):
        if not self.connected:
            raise ConnectionError("broadcast disconnected")
        return await self.frames.get()

    async def operate(self, operation, target, ref):
        return Receipt(ref, None, "REJECTED" if self.connected and
                       (ref.self_id, ref.session_id) == self.identity else "STALE")

    async def send_chat(self, binding, text, ref):
        speech = binding.speech
        try:
            request_valid = valid_id(ref.request_id)
        except (ValueError, TypeError):
            request_valid = False
        if (not self.connected or (ref.self_id, ref.session_id) != self.identity
                or binding.session_id != ref.session_id or not request_valid
                or speech.route != self.route
                or self._inputs.get(speech.sequence) != speech or not valid_text(text)
                or ref.request_id in self._requests
                ):
            return ChatReceipt(ref, binding, "REJECTED")
        # An input is consumed as part of delivery, even if bounded output
        # history later retires. New request IDs cannot replay the same comment.
        del self._inputs[speech.sequence]
        self._requests.add(ref.request_id)
        # Feedback correlation is bounded, while used request IDs remain
        # retired for the lifetime of the session.
        self._outputs[ref.request_id] = MockBroadcastOutput(ref, self.route, speech.sequence, text)
        if len(self._outputs) > _MAX_HISTORY:
            self._outputs.popitem(last=False)
        return ChatReceipt(ref, binding, "SENT")

    async def close(self):
        self.connected = False
        self._inputs.clear()
        self._requests.clear()
