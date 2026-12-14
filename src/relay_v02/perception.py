"""Session-scoped CPU Perception; omitted still-current state is preserved."""

import asyncio
from collections.abc import Callable
from dataclasses import dataclass, replace
from itertools import count

from .chat import Speech
from .state import nonempty, require


@dataclass(frozen=True)
class State:
    type: str
    value: int | None
    subject: str = "self"

    @property
    def status(self):
        return "UNKNOWN" if self.value is None else "OBSERVED"


@dataclass(frozen=True)
class Frame:
    self_id: str
    session_id: str
    sequence: int
    observed_at: int  # Unix milliseconds
    percepts: tuple[State, ...]
    speech: tuple[Speech, ...] = ()


@dataclass(frozen=True)
class Observation:
    state: State
    frame: Frame | None


LIMITS = {"Inventory": 64, "Stationary": 1, "BodyBusy": 1, "Threat": 1, "AtShelter": 1}
KINDS = {"BodyHealth", "BodyHunger", "ReturnMargin", *LIMITS}


class Perception:
    def __init__(self, self_id, session_id):
        self.self_id = self_id
        self.session_id = session_id
        self.sequence = -1
        self._speech_sequence = -1
        self._cache = {}
        self._updated = asyncio.Event()
        self._subscriptions = {}
        self._ids = count()
        self._frame_receivers = {}

    def subscribe(self, types, receiver: Callable[[Observation], None]):
        token = next(self._ids)
        self._subscriptions[token] = (frozenset(types), receiver)
        return token

    def unsubscribe(self, token):
        self._subscriptions.pop(token, None)

    def subscribe_frames(self, receiver):
        token = next(self._ids)
        self._frame_receivers[token] = receiver
        return lambda: self._frame_receivers.pop(token, None)

    def get(self, kind, subject="self"):
        return self._cache.get((kind, subject), Observation(State(kind, None, subject), None))

    async def wait_through(self, sequence):
        while self.sequence < sequence:
            await self._updated.wait()

    def receive(self, frame: Frame):
        if (frame.self_id, frame.session_id) != (self.self_id, self.session_id):
            return False
        require(type(frame.sequence) is int and frame.sequence >= 0, "invalid sequence")
        if frame.sequence <= self.sequence:
            return False
        require(
            type(frame.observed_at) is int
            and frame.observed_at >= 0
            and isinstance(frame.percepts, tuple)
            and isinstance(frame.speech, tuple)
            and all(isinstance(item, Speech) for item in frame.speech)
        )
        speech_sequence = self._speech_sequence
        fresh = []
        for item in frame.speech:
            if item.sequence > speech_sequence:
                speech_sequence = item.sequence
                fresh.append(item)
        if len(fresh) != len(frame.speech):
            frame = replace(frame, speech=tuple(fresh))
        updates = {}
        changes = []
        for item in frame.percepts:
            require(
                isinstance(item, State) and item.type in KINDS and nonempty(item.subject),
                "invalid State",
            )
            require(
                item.value is None
                or (type(item.value) is int and 0 <= item.value <= LIMITS.get(item.type, 20)),
                "invalid value",
            )
            key = (item.type, item.subject)
            require(key not in updates, "duplicate State")
            updates[key] = Observation(item, frame)
            if key not in self._cache or self._cache[key].state != item:
                changes.append(updates[key])
        self.sequence = frame.sequence
        self._speech_sequence = speech_sequence
        self._cache.update(updates)
        for receiver in tuple(self._frame_receivers.values()):
            receiver(frame)
        self._updated.set()
        self._updated.clear()
        for observation in changes:
            for types, receiver in tuple(self._subscriptions.values()):
                if observation.state.type in types:
                    receiver(observation)
        return True
