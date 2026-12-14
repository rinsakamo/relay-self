"""Pure B3 observation fence for existing Mineflayer lifecycle events."""

from dataclasses import dataclass
from enum import Enum, auto

from .python_protocol import (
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

        kind = message.kind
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
            if self._phase not in (BodyPhase.STARTING, BodyPhase.RESYNC) or not usable:
                self._fence(BodyPhase.HELD)
                return None
            self._epoch = BodyEpoch(self._session, self._sequence)
            self._phase = BodyPhase.LIVE
        if self._epoch is None or not usable:
            return None
        return BodyObservation(self._epoch, message.seq, message.snapshot)
