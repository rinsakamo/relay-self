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
        self._recent: dict[Cell, None] = {}

    def _reset(self):
        self._scope = None
        self._learning.clear()
        self._expected.clear()
        self._emitted.clear()
        self._recent.clear()

    def _retire(self, cell):
        self._recent.pop(cell, None)
        self._learning.pop(cell, None)
        self._expected.pop(cell, None)
        for key in tuple(self._emitted):
            if key[0] == cell:
                del self._emitted[key]

    def _touch(self, cell, current):
        if cell not in self._recent and len(self._recent) >= _MAX_SITES:
            self._retire(next(key for key in self._recent if key not in current))
        self._recent.pop(cell, None)
        self._recent[cell] = None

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
        current = {block.key[:3] for block in objects.blocks}
        for block in objects.blocks:
            cell = block.key[:3]
            known = self._expected.get(cell)
            if known is None:
                if vantage is None:
                    continue
                self._touch(cell, current)
                prior = self._learning.get(cell)
                if prior is not None and prior[0] == block and prior[1] != vantage:
                    self._expected[cell] = (block, frame.sequence)
                    del self._learning[cell]
                else:
                    # Repeated sightings at the same position are one witness.
                    self._learning[cell] = (block, vantage)
                continue
            self._touch(cell, current)
            expected, sequence = known
            mismatch_key = (cell, block.block)
            if found is None and expected != block and mismatch_key not in self._emitted:
                if len(self._emitted) >= _MAX_MISMATCHES:
                    # A contradiction is tied to retained expectation evidence.
                    # Retire the oldest non-current site as one unit; never
                    # drop a suppression record and re-emit the same mismatch.
                    other = next((key for key in self._recent if key not in current
                                  and any(k[0] == key for k in self._emitted)), None)
                    if other is None:
                        # No older unrelated site can be retired. The present
                        # expectation is now uncertain, requiring two fresh,
                        # independent sightings to establish a replacement.
                        self._retire(cell)
                        if vantage is not None:
                            self._touch(cell, current)
                            self._learning[cell] = (block, vantage)
                        continue
                    self._retire(other)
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
