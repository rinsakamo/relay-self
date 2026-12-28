"""Durable sleep-site experience, never a current WorldBody route or grant."""

import re
from dataclasses import dataclass

from .observations import valid_value
from .recent import remember_recent
from .sleep import bed_target


def witnessed_bed_cell(event):
    """Only a correlated, completed SLEEP run contributes historical knowledge."""
    payload = event.get("payload", {})
    if (event.get("event_type"), event.get("source"), payload.get("skill_id"),
            payload.get("operation"), payload.get("outcome"), payload.get("reason")) != (
            "RUN_ENDED", "Execution", "SLEEP", "SLEEP", "SUCCESS", "OBSERVED_SLEEP"):
        return None
    before, after, native = (payload.get(name) for name in ("before", "after", "native_evidence"))
    if not all(isinstance(row, dict) for row in (before, after, native)):
        return None
    cell = tuple(before.get(f"bed_{axis.lower()}") for axis in "XYZ")
    if not all(type(n) is int and valid_value(f"Bed{axis}", n)
               for axis, n in zip("XYZ", cell, strict=True)):
        return None
    bounds = tuple(native.get(k) for k in ("before", "sleeping", "after"))
    if (payload.get("target") != bed_target(cell) or before.get("sleeping") == 1
            or after.get("sleeping") != 0
            or not isinstance(native.get("native_session"), str) or not native["native_session"]
            or not all(type(n) is int and 0 < n < 2**53 for n in bounds)
            or not bounds[0] < bounds[1] < bounds[2]):
        return None
    return cell


@dataclass(frozen=True)
class HistoricalBed:
    session_id: str
    event_id: str
    at: str
    cell: tuple[int, int, int]
    geometry: dict | None = None

    def view(self):
        data = dict(
            bed=list(self.cell), source="OBSERVED_SLEEP", at=self.at,
            epistemic_status="REMEMBERED",
            scope_relationship="PAST_SESSION_CURRENT_WORLD_BODY_UNKNOWN",
        )
        if self.geometry is not None:
            data["observed_living_space"] = self.geometry
        return data


@dataclass(frozen=True)
class CurrentHome:
    """Currently requalified bed-area location, not a MOVE route or ownership."""

    level: str
    epoch: int
    cell: tuple[int, int, int]

    def __post_init__(self):
        if (not isinstance(self.level, str) or not re.fullmatch(r"[a-z0-9_.:/-]{1,128}",self.level)
                or type(self.epoch) is not int or not 0 < self.epoch < 2**53
                or type(self.cell) is not tuple or len(self.cell) != 3
                or not all(type(n) is int and valid_value("Position"+axis,n)
                           for axis,n in zip("XYZ",self.cell,strict=True))):
            raise ValueError("invalid current home")

    @property
    def scope(self):
        return self.level, self.epoch

    @property
    def x(self):
        return self.cell[0]

    @property
    def y(self):
        return self.cell[1]

    @property
    def z(self):
        return self.cell[2]


def placement_cell(target):
    """Decode an already offered PLACE target, not a location grant."""
    try:
        level, rest = target.split("@", 1)
        epoch, x, y, z = rest.split("#", 1)[0].split(":")
        scope = (level, int(epoch))
        cell = tuple(map(int, (x, y, z)))
        if not level or scope[1] < 1:
            return None
        return scope, cell
    except (ValueError, AttributeError):
        return None


class HomeMaintenance:
    """One current-body history of proven local placements, not a house plan.

    A remembered placement plus a newly qualified empty same cell is a
    repair opportunity. Current HOME is requalified by Body on every use.
    """

    def __init__(self):
        self._scope = None
        self._placements = {}
        self.targets = ()

    def _current(self, frame, epoch, home, scope):
        key = (frame.session_id, epoch, scope) if scope is not None else None
        if frame.body_change or key is not None and key != self._scope:
            self._placements.clear()
            self.targets = ()
            self._scope = key
        return home is not None and key is not None and key == self._scope

    @staticmethod
    def _near_home(target, home, scope):
        decoded = placement_cell(target)
        if decoded is None or decoded[0] != scope:
            return False
        _, (x, y, z) = decoded
        return (max(abs(x-home.x), abs(z-home.z)) <= 2
                and 0 <= y-home.y <= 2)

    def completed(self, frame, epoch, home, scope, target):
        if (not self._current(frame, epoch, home, scope)
                or not self._near_home(target, home, scope)
                or not any(row.type == "PlaceCell" and row.subject == target and row.value == 1
                           for row in frame.percepts)):
            return
        remember_recent(self._placements, (home.cell, target), None, 64)

    def observe(self, frame, epoch, home, scope, offers):
        previous = self.targets
        self.targets = ()
        if self._current(frame, epoch, home, scope):
            self.targets = tuple(target for target in offers
                                 if (home.cell, target) in self._placements
                                 and self._near_home(target, home, scope)
                                 and any(s.type == "PlaceCell" and s.subject == target and s.value == 0
                                         for s in frame.percepts))
        return self.targets != previous
