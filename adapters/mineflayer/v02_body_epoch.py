"""Pure B3 observation fence for existing Mineflayer lifecycle events."""

from dataclasses import dataclass
from enum import Enum, auto

from .python_protocol import (
    MineflayerActor,
    MineflayerAdapterErrorMessage,
    MineflayerConnectionEnd,
    MineflayerMessage,
    MineflayerObservation,
    MineflayerSnapshot,
)


class BodyPhase(Enum):
    STARTING = auto()
    LIVE = auto()
    DEAD = auto()
    RESYNC = auto()
    HELD = auto()
    ENDED = auto()


@dataclass(frozen=True)
class BodyEpoch:
    native_session_id: str
    spawn_sequence: int


@dataclass(frozen=True)
class BodyObservation:
    epoch: BodyEpoch
    native_sequence: int
    snapshot: MineflayerSnapshot


class BodyObservationFence:
    """One native session; accepts observations, never authorizes operations."""

    def __init__(self, native_session_id: str):
        self._session = native_session_id
        self._sequence = -1
        self._phase = BodyPhase.STARTING
        self._epoch: BodyEpoch | None = None
        self._actor: MineflayerActor | None = None

    @property
    def phase(self) -> BodyPhase:
        return self._phase

    def _fence(self, phase: BodyPhase) -> None:
        self._phase = phase
        self._epoch = None

    def observe(self, message: MineflayerMessage) -> BodyObservation | None:
        if message.session_id != self._session or message.seq <= self._sequence:
            return None
        self._sequence = message.seq
        if isinstance(message, MineflayerConnectionEnd):
            self._fence(BodyPhase.ENDED)
        if self._phase in (BodyPhase.HELD, BodyPhase.ENDED):
            return None
        if isinstance(message, MineflayerAdapterErrorMessage):
            self._fence(BodyPhase.HELD)
            return None
        if not isinstance(message, MineflayerObservation):
            return None

        kind, actor = message.kind, message.snapshot.actor
        # A death is an observation about this actor, not merely a zero-HP
        # packet with a higher wire sequence. Keep the binding through resync.
        if self._phase is BodyPhase.LIVE and actor != self._actor:
            self._fence(BodyPhase.HELD)
            return None
        if kind == "death":
            valid = self._phase in (BodyPhase.LIVE, BodyPhase.RESYNC, BodyPhase.DEAD)
            self._fence(BodyPhase.DEAD if valid else BodyPhase.HELD)
            return None
        if kind == "respawn":
            # Raw respawn comes before the bridge's health-synchronized spawn.
            valid = self._phase in (BodyPhase.DEAD, BodyPhase.RESYNC)
            self._fence(BodyPhase.RESYNC if valid else BodyPhase.HELD)
            return None
        usable = message.snapshot.health > 0 and len(
            {item.slot for item in message.snapshot.inventory}
        ) == len(message.snapshot.inventory)
        if kind == "spawn":
            # The pinned 1.21.8 bridge binds the entity at login. Its respawn
            # renews spawn_seq only. Historical actorless streams stay actorless.
            old_id = self._actor.entity_id if self._actor else None
            new_id = actor.entity_id if actor else None
            if (
                self._phase not in (BodyPhase.STARTING, BodyPhase.RESYNC)
                or not usable
                or (actor is not None and actor.spawn_seq != message.seq)
                or (self._phase is BodyPhase.RESYNC and old_id != new_id)
            ):
                self._fence(BodyPhase.HELD)
                return None
            self._actor = actor
            self._epoch = BodyEpoch(self._session, self._sequence)
            self._phase = BodyPhase.LIVE
        if self._epoch is None or not usable:
            return None
        return BodyObservation(self._epoch, message.seq, message.snapshot)
