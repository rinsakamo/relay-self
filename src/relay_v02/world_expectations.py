"""Session-local WORLD expectations, promoted only from bounded positive observations."""

from __future__ import annotations

from dataclasses import dataclass
from typing import TYPE_CHECKING

from .observations import ObservedBlock, valid_observed_objects, valid_value

if TYPE_CHECKING:
    from .perception import Frame

_FRESH_FRAMES = 64
_MAX_SITES = 32
_MAX_MISMATCHES = 64
_AXES = ("PositionX", "PositionY", "PositionZ")
Scope = tuple[str, str, int, str, int]
Cell = tuple[int, int, int]


@dataclass(frozen=True)
class WorldMismatch:
    scope: Scope
    expected: ObservedBlock
    observed: ObservedBlock
    expected_sequence: int
    observation_sequence: int

    def view(self):
        # The evidence retains its exact scope and site. A prompt needs kinds,
        # not coordinates or permission to operate.
        return {
            "expected": self.expected.block,
            "observed": self.observed.block,
            "expected_sequence": self.expected_sequence,
            "observation_sequence": self.observation_sequence,
        }


def _vantage(frame: Frame) -> Cell | None:
    values = {
        state.type: state.value
        for state in frame.percepts if state.subject == "self" and state.type in _AXES
    }
    sight = tuple(values.get(axis) for axis in _AXES)
    if all(type(n) is int and valid_value(axis, n) for axis, n in zip(_AXES, sight, strict=True)):
        return sight
    return None


class WorkingWorld:
    """A small typed part of Understanding, intentionally not a persistent map."""

    def __init__(self):
        self._identity = None
        self._scope: Scope | None = None
        self._last_body_sequence = -1
        self._learning: dict[Cell, tuple[ObservedBlock, Cell]] = {}
        self._expected: dict[Cell, tuple[ObservedBlock, int]] = {}
        self._emitted: dict[tuple[Cell, str], int] = {}

    def _reset(self):
        self._scope = None
        self._learning.clear()
        self._expected.clear()
        self._emitted.clear()

    def observe(self, frame: Frame, body_epoch: int) -> WorldMismatch | None:
        identity = frame.self_id, frame.session_id, body_epoch
        if identity != self._identity:
            self._identity, self._last_body_sequence = identity, -1
            self._reset()
        if (not frame.percepts and frame.body_change is None) or (
            frame.sequence <= self._last_body_sequence
        ):
            return None
        self._last_body_sequence = frame.sequence
        if frame.body_change is not None:
            self._reset()
            return None
        objects = frame.observed_objects
        if objects is None or not valid_observed_objects(objects, frame.sequence):
            return None  # No positive evidence; absence is not a contradiction.
        scope = (*identity, *objects.scope)
        if self._scope != scope:
            self._reset()
            self._scope = scope
        vantage = _vantage(frame)
        found = None
        for block in objects.blocks:
            cell = block.key[:3]
            known = self._expected.get(cell)
            if known is None:
                if vantage is None:
                    continue
                prior = self._learning.get(cell)
                if prior is not None and prior[0] == block and prior[1] != vantage:
                    self._expected[cell] = (block, frame.sequence)
                    del self._learning[cell]
                elif prior is not None or len(self._learning) + len(self._expected) < _MAX_SITES:
                    # Repeated sightings at the same position are one witness.
                    self._learning[cell] = (block, vantage)
                continue
            expected, sequence = known
            mismatch_key = (cell, block.block)
            if (
                found is None and expected != block
                and mismatch_key not in self._emitted and len(self._emitted) < _MAX_MISMATCHES
            ):
                self._emitted[mismatch_key] = frame.sequence
                found = WorldMismatch(scope, expected, block, sequence, frame.sequence)
        return found

    def matches(self, evidence: WorldMismatch, frame: Frame | None, body_epoch: int, sequence: int) -> bool:
        if (
            evidence.scope != self._scope or frame is None or not frame.percepts
            or frame.body_change is not None or frame.observed_objects is None
            or not valid_observed_objects(frame.observed_objects, frame.sequence)
            or (*evidence.scope[:2], body_epoch) != self._identity
            or (frame.self_id, frame.session_id, body_epoch, *frame.observed_objects.scope) != evidence.scope
            or not evidence.observation_sequence <= frame.sequence <= sequence
            or frame.sequence != self._last_body_sequence
            or sequence - evidence.observation_sequence > _FRESH_FRAMES
        ):
            return False
        key = evidence.expected.key[:3]
        return (
            self._expected.get(key) == (evidence.expected, evidence.expected_sequence)
            and evidence.expected.block != evidence.observed.block
            and evidence.observed.key[:3] == key
            and self._emitted.get((key, evidence.observed.block)) == evidence.observation_sequence
            and evidence.observed in frame.observed_objects.blocks
        )
