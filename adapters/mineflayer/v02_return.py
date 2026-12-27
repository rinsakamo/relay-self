"""C1 return perception. The route planner cannot certify presence or usability."""

import math
from collections.abc import Callable
from dataclasses import dataclass

from relay_v02.observations import valid_value

from .python_protocol import MineflayerActor, MineflayerObservation


@dataclass(frozen=True)
class ShelterReadback:
    """Current site from the exclusive World owner, not a coordinate or model guess."""

    world: str
    level: str
    native_session: str
    sequence: int
    request_id: str | None
    actor: MineflayerActor
    site: str
    usable: bool | None
    present: bool | None


@dataclass(frozen=True)
class TravelEstimate:
    """Current estimate supported by actual observed travel, not presence evidence."""

    site: str
    direction: str
    remaining: float
    ticks: int
    evidence_ref: str


@dataclass(frozen=True)
class RouteFix:
    """One projected MOVE target. Only the adjacent source uses distance for arrival."""

    native_session: str
    sequence: int
    destination: str
    direction: str | None
    remaining: float | None
    return_margin: int | None
    arrived: bool

    def matches(self, event):
        return (self.native_session, self.sequence) == (event.session_id, event.seq)

    @property
    def release_ms(self):
        # Bounded early release near a target; 200 ms native watchdog is unchanged.
        return 100 if self.remaining < 0.9 else 150 if self.remaining < 1.4 else 200


def _ref(value):
    return (
        type(value) is str and 0 < len(value) <= 128
        and value == value.strip() and value.isprintable()
    )


def known_daylight(clock):
    if clock is None or clock.time_of_day >= 24000 or clock.is_day != (clock.time_of_day < 13000):
        return None
    return clock.is_day


@dataclass(frozen=True)
class ShelterReturn:
    """One injected owner source for this exact world and level, never an operation grant.

    Only the existing exclusive owner can provide registered-site readback,
    including current usability. The separate travel estimate is optional.
    """

    world: str
    level: str
    dusk_tick: int
    ticks_per_unit: int
    read: Callable[[MineflayerObservation], tuple[ShelterReadback, TravelEstimate | None] | None]

    def __post_init__(self):
        if not (
            _ref(self.world) and _ref(self.level) and callable(self.read)
            and type(self.dusk_tick) is int and 0 < self.dusk_tick < 24000
            and type(self.ticks_per_unit) is int and self.ticks_per_unit > 0
        ):
            raise ValueError("return requires a verified World scope and clock units")

    def project(self, row, *, clock_current):
        current = row.snapshot
        p = current.position
        if (
            current.actor is None or current.health <= 0 or not current.nearby_ready
            or row.kind in ("spawn", "death", "respawn", "forcedMove")
            or not all(valid_value(k, math.floor(v)) for k, v in (
                ("PositionX", p.x), ("PositionY", p.y), ("PositionZ", p.z)
            ))
        ):
            return None
        value = self.read(row)
        if type(value) is not tuple or len(value) != 2:
            return None
        witness, travel = value
        if (
            type(witness) is not ShelterReadback
            or (witness.world, witness.level) != (self.world, self.level)
            or witness.native_session != row.session_id
            or type(witness.sequence) is not int or witness.sequence != row.seq
            or witness.request_id != row.request_id
            or (row.kind == "probe" and row.request_id is None)
            or type(witness.actor) is not MineflayerActor or witness.actor != current.actor
            or not _ref(witness.site)
            or witness.usable is not True or type(witness.present) is not bool
        ):
            return None
        clock = current.time
        if (
            witness.present or not clock_current or clock is None
            or known_daylight(clock) is None
            or type(travel) is not TravelEstimate or travel.site != witness.site
            or travel.direction not in ("forward", "back", "left", "right")
            or type(travel.remaining) not in (int, float)
            or not 0 < travel.remaining <= 60_000_000
            or type(travel.ticks) is not int or travel.ticks <= 0 or not _ref(travel.evidence_ref)
        ):
            return RouteFix(row.session_id, row.seq, witness.site, None, None, None, witness.present)

        # Tick units are deliberately coarse; round dusk down and travel up.
        dusk = max(0, self.dusk_tick - clock.time_of_day) if clock.is_day else 0
        unit = self.ticks_per_unit
        reserve = min(20, max(0, dusk // unit - (travel.ticks + unit - 1) // unit))
        return RouteFix(
            row.session_id, row.seq, witness.site, travel.direction, travel.remaining, reserve, False
        )
