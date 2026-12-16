"""Session-scoped CPU Perception; omitted still-current state is preserved."""

import asyncio
from collections.abc import Callable
from dataclasses import dataclass, replace
from itertools import count

from .chat import Speech
from .observations import operation_ready, valid_value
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
class DamageEvent:
    # A source-bound occurrence, not cached Threat or measured health.

    source_entity_id: int | None = None
    source_seen_since: int | None = None

    @property
    def observed_source(self):
        if self.source_entity_id is not None:
            return f"{self.source_entity_id}:{self.source_seen_since}"
        return None


@dataclass(frozen=True)
class Frame:
    self_id: str
    session_id: str
    sequence: int
    observed_at: int  # Unix milliseconds
    percepts: tuple[State, ...]
    speech: tuple[Speech, ...] = ()
    body_change: str | None = None  # Authoritative adapter event, not inferred from a meter.
    native_probe: str | None = None  # Correlation only; a probe grants no operation.
    damage: DamageEvent | None = None


@dataclass(frozen=True)
class Observation:
    state: State
    frame: Frame | None


class Perception:
    def __init__(self, self_id, session_id):
        self.self_id = self_id
        self.session_id = session_id
        self.sequence = -1
        self.body_sequence = -1
        self._speech_sequence = -1
        self.body_epoch = 0
        self.body_since = -1
        self.body_available = True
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

    def confirmed(self, kind):
        # Mocks without a readiness contract are unchanged. LiveBody emits each
        # readiness field on every accepted body frame, including UNKNOWN.
        observation = self.get(kind)
        return self.body_available and (observation.frame is None or observation.state.value == 1)

    def operation_ready(self, operation):
        return self.body_available and operation_ready(
            operation, self.confirmed("HandReady"), self.confirmed("NearbyReady")
        )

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
        if not self.body_available and frame.body_change is None:
            return False  # No life, target or message can leak across the resync gap.
        damage = frame.damage
        if damage is not None:
            require(
                isinstance(damage, DamageEvent)
                and self.body_sequence >= 0
                and not frame.percepts and not frame.speech
                and frame.body_change is None and frame.native_probe is None
                and (
                    (damage.source_entity_id is None and damage.source_seen_since is None)
                    or (type(damage.source_entity_id) is int and damage.source_entity_id >= 0
                        and type(damage.source_seen_since) is int
                        and max(1, self.body_since) <= damage.source_seen_since <= self.body_sequence)
                ),
                "invalid damage occurrence",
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
                isinstance(item, State) and nonempty(item.subject),
                "invalid State",
            )
            require(
                valid_value(item.type, item.value),
                "invalid value",
            )
            key = (item.type, item.subject)
            require(key not in updates, "duplicate State")
            updates[key] = Observation(item, frame)
            if key not in self._cache or self._cache[key].state != item:
                changes.append(updates[key])
        if frame.body_change is not None:
            health = updates.get(("BodyHealth", "self"))
            died = frame.body_change == "DIED"
            require(
                frame.body_change == ("DIED" if self.body_available else "RESTORED")
                and health is not None
                and health.state.value is not None
                and (
                    (health.state.value == 0 and not frame.speech and len(updates) == 1)
                    if died
                    else health.state.value > 0
                ),
                "unconfirmed body transition",
            )
            self.body_available = not died
            if died:
                self.body_epoch += 1
            else:
                self.body_since = frame.sequence
            self._cache.clear()
            changes = [] if died else list(updates.values())
        self.sequence = frame.sequence
        if frame.percepts or frame.body_change:
            self.body_sequence = frame.sequence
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
