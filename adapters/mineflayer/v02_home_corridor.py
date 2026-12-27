"""Owner-bound projection for one real, reciprocal C1 corridor; no effect IO."""

import math
from dataclasses import dataclass

from relay_v02.perception import State

from .v02_return import RouteFix, ShelterReadback, ShelterReturn, TravelEstimate

_LEGS = ("enter", "leave", "return")
_FENCES = {"spawn", "death", "respawn", "forcedMove"}


def _position(row):
    p = row.snapshot.position
    return p.x, p.y, p.z


def _tick(row):
    clock = row.snapshot.time
    return clock.day * 24000 + clock.time_of_day if clock is not None else None


@dataclass(frozen=True)
class NativeCorridorBinding:
    world: str
    level: str
    dusk_tick: int
    ticks_per_unit: int

    def for_self(self, _self_id):
        # LiveBody connects only with the currently owned and empty/settled journal.
        return CorridorProjection(self)


class CorridorProjection:
    """Native owns the lane. Canonical MOVE settlement alone advances this owner."""

    def __init__(self, scope):
        self.site = self.anchor = self.departed = None
        self.index = self.last_after = 0
        self.closed = False
        self.return_view = ShelterReturn(
            scope.world, scope.level, scope.dusk_tick, scope.ticks_per_unit, self._read_return
        )

    def retire(self):
        self.closed = True

    def _access(self, row):
        access = row.home_access
        if (
            self.site is None or self.closed or not access or row.kind in _FENCES
            or (row.session_id, row.snapshot.actor) != self.anchor
            or (access.level, access.pad) != (self.return_view.level, self.site[1])
        ):
            return None
        return access

    def _read_return(self, row):
        access = self._access(row)
        if access is None:
            return None
        site = ":".join(map(str, access.pad))
        witness = ShelterReadback(
            self.return_view.world, access.level, row.session_id, row.seq,
            row.request_id, row.snapshot.actor, site, True, access.present,
        )
        travel = None
        step = row.snapshot.footing
        if (
            self.departed is not None and not access.present and step is not None
            and step.leg == "return" and _position(row) == _position(self.departed.after[-1])
            and row.seq > self.last_after and _tick(row) is not None
            and _tick(row) >= _tick(self.departed.after[-1])
        ):
            remaining = self._distance(row, access.pad)
            travel = TravelEstimate(
                site, "forward", remaining,
                _tick(self.departed.after[-1]) - _tick(self.departed.before),
                "corridor:" + self.departed.before.request_id,
            )
        return witness, travel

    @staticmethod
    def _distance(row, cell):
        x, _, z = _position(row)
        return math.hypot(x - cell[0] - 0.5, z - cell[2] - 0.5)

    def project(self, row, *, clock_current):
        if row.kind in _FENCES:
            if self.site is not None:
                self.retire()
            return None
        step, actor = row.snapshot.footing, row.snapshot.actor
        if (
            self.closed or self.index == len(_LEGS) or not step or not actor
            or step.leg != _LEGS[self.index] or row.seq <= self.last_after
        ):
            return None
        x, y, z = map(math.floor, _position(row))
        if self.site is None:
            if step.issued or step.leg != "enter" or step.source_seq != row.seq:
                self.retire()
                return None
            self.site = ((x, y, z), (x + step.dx, y, z + step.dz))
            self.anchor = (row.session_id, actor)
        origin, pad = self.site
        sign = -1 if step.leg == "leave" else 1
        if (row.session_id, actor) != self.anchor or (
            step.dx, step.dz
        ) != (sign * (pad[0] - origin[0]), sign * (pad[2] - origin[2])):
            self.retire()
            return None
        cell = (x, y, z)
        if cell not in self.site:
            self.retire()
            return None
        if step.leg == "return":
            return self.return_view.project(row, clock_current=clock_current)
        goal = origin if step.leg == "leave" else pad
        access = self._access(row)
        if step.leg == "leave" and (access is None or access.present != (cell == pad)):
            return None
        return RouteFix(
            row.session_id, row.seq, f"step:{step.source_seq}", step.control,
            self._distance(row, goal), None, cell == goal,
        )

    def states(self, row, fix):
        access, step = self._access(row), row.snapshot.footing
        stepping = fix is not None and step.leg != "return"
        return (
            State("AtShelter", int(access.present) if access is not None else None),
            State("StepBack", int(step.leg == "leave") if stepping else None),
            State("StepTarget", step.source_seq if stepping else None),
            State("StepOpen", int(not step.issued) if stepping else None),
            State("AtStep", int(fix.arrived) if stepping else None),
            State("ReturnMargin", fix.return_margin if fix is not None else None),
        )

    @staticmethod
    def eligible(row, target, fix):
        if fix is None or not fix.matches(row) or fix.arrived:
            return False
        step = row.snapshot.footing
        return bool(step and not step.issued and (
            target == fix.destination if step.leg != "return" else
            target == "shelter" and fix.return_margin is not None and fix.return_margin < 5
        ))

    def completed(self, proof, arrived):
        """Only called after real WAL settlement by the canonical MOVE transaction."""
        before, after = proof.before, proof.after[-1]
        step = before.snapshot.footing
        a, b = _position(before), _position(after)
        forward = (b[0] - a[0]) * step.dx + (b[2] - a[2]) * step.dz
        if (
            self.closed or self.index >= len(_LEGS) or step.leg != _LEGS[self.index]
            or not arrived or forward <= 0 or (after.session_id, after.snapshot.actor) != self.anchor
            or _tick(after) <= _tick(before)
        ):
            self.retire()
            return
        if step.leg == "leave":
            self.departed = proof
        self.last_after = after.seq
        self.index += 1
