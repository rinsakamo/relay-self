"""State-only CPU subset. An omitted key keeps its previous observation."""

import asyncio
from collections.abc import Callable
from dataclasses import dataclass
from itertools import count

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


@dataclass(frozen=True)
class Observation:
    state: State
    frame: Frame | None


class Perception:
    def __init__(self, self_id, session_id):
        self.self_id = self_id
        self.session_id = session_id
        self.sequence = -1
        self._cache = {}
        self._updated = asyncio.Event()
        self._subscriptions = {}
        self._ids = count()

    def subscribe(self, types, receiver: Callable[[Observation], None]):
        token = next(self._ids)
        self._subscriptions[token] = (frozenset(types), receiver)
        return token

    def unsubscribe(self, token):
        self._subscriptions.pop(token, None)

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
        )
        updates = {}
        changes = []
        for item in frame.percepts:
            require(
                isinstance(item, State)
                and item.type in ("BodyHealth", "BodyHunger", "Inventory", "Stationary")
                and nonempty(item.subject),
                "invalid State",
            )
            require(
                item.value is None
                or (
                    type(item.value) is int
                    and 0 <= item.value <= {"Inventory": 64, "Stationary": 1}.get(item.type, 20)
                ),
                "invalid value",
            )
            key = (item.type, item.subject)
            require(key not in updates, "duplicate State")
            updates[key] = Observation(item, frame)
            if key not in self._cache or self._cache[key].state != item:
                changes.append(updates[key])
        self.sequence = frame.sequence
        self._cache.update(updates)
        self._updated.set()
        self._updated.clear()
        for observation in changes:
            for types, receiver in tuple(self._subscriptions.values()):
                if observation.state.type in types:
                    receiver(observation)
        return True
