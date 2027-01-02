"""Movement proposals; a fixed place is not control or path authority."""

import re
from dataclasses import dataclass, field
from math import hypot, isfinite

from .observations import observed_entity_kind
from .prerequisites import item_name

WALK_STRENGTH = 0.06  # An ordinary weak option, below this trial's first-look interest.
APPROACH_GOAL = "exploration:APPROACH_ENTITY:self"
_DIRECTIONS = {"forward": "正面", "left": "左", "right": "右", "back": "後ろ"}
_DESTINATION = re.compile(
    r"place:([1-9][0-9]{0,15}):(0|-?[1-9][0-9]{0,7}):(0|-?[1-9][0-9]{0,3}):(0|-?[1-9][0-9]{0,7})"
)
FRONTIER_DISTANCE = 16
FRONTIER_ARRIVAL_MIN = 15.35
_ROUTE_KEY = re.compile(r"[0-9a-f]{64}")
_SUBJECT = re.compile(r"subject:(0|[1-9][0-9]{0,15}):([1-9][0-9]{0,15})")
APPROACH_OFFER_LIMIT = 16
_FRONTIER = re.compile(r"frontier:([1-9][0-9]{0,15}):(?:(forward|left|right|back):)?16")
MOVE_DESTINATION_LIMIT_SECONDS = 120
MOVE_DESTINATION_MAX_SEGMENTS = 80
# Diagnostic telemetry, not new state or authority for a subsequent operation.
MOVE_STOP_CAUSES = frozenset({
    "SUPPORT", "FOOT_CLEARANCE", "HEAD_CLEARANCE", "TERRAIN_UNKNOWN",
    "ENTITY_OCCUPIED", "ENTITY_UNKNOWN", "NO_ROUTE", "STANCE", "JUMP_ALIGNMENT",
    "JUMP_CLEARANCE", "DESCENT_ALIGNMENT", "TARGET_LOST", "DISTANCE_LIMIT", "TIME_LIMIT", "NO_PROGRESS",
    "PLAN_NO_PROGRESS", "CONTROL_NO_PROGRESS", "INTERRUPTED", "MODEL_UNSUPPORTED",
})
# Correlated no-effect START refusals: physical route and subject observation
# are deliberately distinct. Both use the same existing durable close path.
SUBJECT_START_REFUSALS = frozenset({
    "SUBJECT_MISSING", "SUBJECT_REPLACED", "SUBJECT_INELIGIBLE",
    "SUBJECT_OBSERVATION_MISSING", "SUBJECT_OBSERVATION_CHANGED",
    "SUBJECT_OBSERVATION_EXPIRED", "SUBJECT_OUT_OF_RANGE", "SUBJECT_ALREADY_REACHED",
    "SUBJECT_NOT_WITNESSED", "SUBJECT_NOT_OFFERED",
})
ROUTE_START_REFUSALS = frozenset({"ROUTE_UNCONFIRMED", "ROUTE_UNKNOWN", "ROUTE_BLOCKED"}) | SUBJECT_START_REFUSALS
MOVE_NEXT_WALK = frozenset({"CANDIDATE", "NO_LANE", "UNKNOWN"})
MOVE_DESTINATION_RESULTS = {
    "ARRIVED": ("SUCCESS", "DESTINATION_ARRIVED"),
    "BLOCKED": ("FAILED", "DESTINATION_BLOCKED"),
    "UNKNOWN": ("UNKNOWN", "DESTINATION_UNCONFIRMED"),
    "TARGET_LOST": ("UNKNOWN", "DESTINATION_TARGET_LOST"),
    "INTERRUPTED": ("FAILED", "DESTINATION_INTERRUPTED"),
    "NO_PROGRESS": ("FAILED", "DESTINATION_NO_PROGRESS"),
    "LIMIT": ("UNKNOWN", "DESTINATION_LIMIT"),
}


@dataclass(frozen=True)
class ReflexInput:
    """Exact sampled directional input, not a walking grant or movement effect."""
    source_seq: int
    control: str
    dx: float
    dz: float

    @property
    def direction_xz(self):
        return self.dx, self.dz

    def valid(self, sequence=None):
        return ((sequence is None or sequence == self.source_seq)
                and type(self.source_seq) is int and 0 < self.source_seq < 2**53
                and type(self.control) is str and self.control in _DIRECTIONS
                and all(type(v) in (int, float) and isfinite(v) for v in (self.dx, self.dz))
                and abs(hypot(self.dx, self.dz) - 1) <= 1e-8)


def _valid_place(seq, x, y, z):
    return (
        all(type(v) is int for v in (seq, x, y, z))
        and 0 < seq < 2**53 and abs(y) <= 2048
        and max(abs(x), abs(z)) <= 29_999_980
    )


def frontier_compatible(destination, route_only):
    """An ordinary direct lane can support exploration independent of its animal cue.

    A separate target-specific adaptive first leg is not such a lane. The
    WorldBody still rechecks the selected frontier route before any control.
    """
    return destination is None or (destination.subject is not None and route_only is False)


def subject_target(value):
    match = _SUBJECT.fullmatch(value) if type(value) is str else None
    if match is not None and all(int(n) < 2**53 for n in match.groups()):
        return ApproachSubject(*map(int, match.groups()))
    return None


def valid_destination_target(value):
    match = _DESTINATION.fullmatch(value) if type(value) is str else None
    return subject_target(value) is not None or match is not None and _valid_place(*map(int, match.groups()))


def destination_anchor(value):
    subject = subject_target(value)
    return subject.born_seq if subject is not None else int(value.split(":", 2)[1])


def valid_frontier_target(value):
    match = _FRONTIER.fullmatch(value) if type(value) is str else None
    return match is not None and 0 < int(match[1]) < 2**53


def frontier_target(source_seq, control=None):
    if type(source_seq) is not int or not 0 < source_seq < 2**53:
        return None
    if control is not None and (type(control) is not str or control not in _DIRECTIONS):
        return None
    direction = "" if control is None else f":{control}"
    return f"frontier:{source_seq}{direction}:{FRONTIER_DISTANCE}"


def frontier_control(target):
    match = _FRONTIER.fullmatch(target) if type(target) is str else None
    return match[2] if match is not None and valid_frontier_target(target) else None


# Intent is a scoped current observation, not a StepTarget, grant, or START ID.
# An unsupported controller/unknown map must not imply physical impossibility.
MOVE_INTENT_REASONS = frozenset({
    "MODEL_UNSUPPORTED", "TERRAIN_UNKNOWN", "PLAN_NO_PROGRESS", "NO_ROUTE",
    "ENTITY_UNKNOWN", "ENTITY_OCCUPIED", "SUPPORT", "FOOT_CLEARANCE",
    "HEAD_CLEARANCE", "STANCE", "JUMP_CLEARANCE", "JUMP_ALIGNMENT", "DESCENT_ALIGNMENT",
})
_MOVE_INTENT = re.compile(r"intent:(forward|left|right|back):([0-9a-f]{64})")


@dataclass(frozen=True)
class MoveIntentDirection:
    control: str
    direction_xz: tuple[float, float]
    status: str
    reason: str
    evidence_key: str

    @property
    def target(self):
        return f"intent:{self.control}:{self.evidence_key}"

    @property
    def meaning(self):
        """Stable observation identity, not an exact live direction vector."""
        return self.control, self.status, self.reason, self.evidence_key


def valid_move_intent_target(value):
    return type(value) is str and _MOVE_INTENT.fullmatch(value) is not None


def valid_move_intent_directions(values):
    return (
        type(values) is tuple and len(values) <= len(_DIRECTIONS)
        and all(type(row) is MoveIntentDirection and type(row.control) is str
                and row.control in _DIRECTIONS
                and _bounded_pair(row.direction_xz, 1 + 1e-8)
                and abs(hypot(*row.direction_xz) - 1) <= 1e-8
                and type(row.status) is str and row.status in {"UNKNOWN", "BLOCKED"}
                and type(row.reason) is str and row.reason in MOVE_INTENT_REASONS
                and (row.status == "UNKNOWN" or row.reason not in {
                    "MODEL_UNSUPPORTED", "TERRAIN_UNKNOWN", "PLAN_NO_PROGRESS", "ENTITY_UNKNOWN",
                    "STANCE", "JUMP_ALIGNMENT", "DESCENT_ALIGNMENT",
                })
                and type(row.evidence_key) is str and _ROUTE_KEY.fullmatch(row.evidence_key) is not None
                for row in values)
        and len({row.control for row in values}) == len(values)
    )


@dataclass(frozen=True)
class FrontierDirection:
    control: str
    direction_xz: tuple[float, float]


def valid_frontiers(values):
    return (
        type(values) is tuple and len(values) <= len(_DIRECTIONS)
        and all(type(row) is FrontierDirection and type(row.control) is str
                and row.control in _DIRECTIONS
                and _bounded_pair(row.direction_xz, 1 + 1e-8)
                and abs(hypot(*row.direction_xz) - 1) <= 1e-8 for row in values)
        and len({row.control for row in values}) == len(values)
    )


def _frontier_vectors_match(view):
    if not view.frontiers:
        return True
    if view.origin_xz is None or view.direction_xz is None:
        return False
    order = ("forward", "left", "back", "right")
    for row in view.frontiers:
        x, z = view.direction_xz
        for _ in range((order.index(row.control) - order.index(view.control)) % 4):
            x, z = z, -x
        if abs(x - row.direction_xz[0]) > 1e-8 or abs(z - row.direction_xz[1]) > 1e-8:
            return False
    return True


def frontier_views(view):
    """Only the independent routes attested by this current observation."""
    if not valid_walk_view(view):
        return ()
    if view.frontiers or view.frontiers_checked:
        return tuple(WalkView(row.control, origin_xz=view.origin_xz,
                              direction_xz=row.direction_xz, route_only=True)
                     for row in view.frontiers)
    # Backward-compatible single-grant Body. A target-specific first leg
    # does not create authority to start a direction-only move.
    return (view,) if frontier_compatible(view.destination, view.route_only) else ()


def frontier_view(view, source, target):
    if not valid_frontier_target(target) or view is None:
        return None
    return next((row for row in frontier_views(view)
                 if target == frontier_target(source, row.control if view.frontiers else None)), None)


@dataclass(frozen=True)
class ApproachSubject:
    # Native server observation, not part of L1 display or an execution target.
    entity_id: int
    born_seq: int


@dataclass(frozen=True)
class ItemCollection:
    """One observed collection of the bound drop; server quantity, no inferred arrival."""

    entity_id: int
    born_seq: int
    item: str
    count: int

    @property
    def subject(self):
        return ApproachSubject(self.entity_id, self.born_seq)

    def valid(self, sequence):
        return (
            type(self.entity_id) is int and 0 <= self.entity_id < 2**53
            and type(self.born_seq) is int and 0 < self.born_seq <= sequence
            and item_name(self.item)
            and type(self.count) is int and 1 <= self.count <= 64
        )


@dataclass(frozen=True)
class ScopedItemCollection:
    collector_id: int
    body_spawn: int
    level: str
    epoch: int
    collection: ItemCollection

    def valid(self, sequence):
        return (
            type(self.collector_id) is int and 0 <= self.collector_id < 2**53
            and type(self.body_spawn) is int and 0 < self.body_spawn < sequence
            and type(self.level) is str and re.fullmatch(r"[a-z0-9_.:/-]{1,128}", self.level) is not None
            and type(self.epoch) is int and 0 < self.epoch < 2**53
            and type(self.collection) is ItemCollection and self.collection.valid(sequence - 1)
            and self.body_spawn <= self.collection.born_seq
            and self.collector_id != self.collection.entity_id
        )


@dataclass(frozen=True)
class ApproachArrival:
    """Current subject cell, not a new grant or replacement target."""

    entity_id: int
    born_seq: int
    x: int
    y: int
    z: int

    @property
    def subject(self):
        return ApproachSubject(self.entity_id, self.born_seq)

    @property
    def cell(self):
        return self.x, self.y, self.z

    def valid(self, sequence):
        return (
            type(self.entity_id) is int and 0 <= self.entity_id < 2**53
            and _valid_place(self.born_seq, *self.cell)
            and self.born_seq <= sequence
        )

    def reached(self, cell, *, tracked_identity=False):
        return (
            len(cell) == 3 and all(type(v) is int for v in cell)
            and cell[1] == self.y and max(abs(cell[0] - self.x), abs(cell[2] - self.z)) <= (3 if tracked_identity else 2)
        )


@dataclass(frozen=True)
class WalkDestination:
    seq: int
    x: int
    y: int
    z: int
    source: str
    kind: str
    subject: ApproachSubject | None = None
    tracked_identity: bool = False
    drop_height: int | None = None
    route_key: str | None = None  # Optional observed first-leg material proof for a subject.

    @property
    def target(self):
        if self.tracked_identity and self.subject is not None:
            return f"subject:{self.subject.entity_id}:{self.subject.born_seq}"
        return f"place:{self.seq}:{self.x}:{self.y}:{self.z}"

    @property
    def cell(self):
        return self.x, self.y, self.z

    def reached(self, position):
        # This is the fixed neighbouring area, not the old actor's occupied cell.
        if len(position) != 3 or not all(type(v) is int for v in position):
            return False
        x, y, z = position
        return y == self.y and max(abs(x - self.x), abs(z - self.z)) <= (0 if self.kind in {"item", "home", "descent", "step"} else 2)


def valid_route_key(value):
    return type(value) is str and _ROUTE_KEY.fullmatch(value) is not None


def valid_walk_destination(value, observed_sequence=None):
    return (
        type(value) is WalkDestination and _valid_place(value.seq, *value.cell)
        and (observed_sequence is None or value.seq <= observed_sequence)
        and value.source in ("nearby", "look") and observed_entity_kind(value.kind)
        and ((value.kind == 'descent' and value.source == 'nearby' and value.subject is None
              and type(value.drop_height) is int and 3 < value.drop_height <= 16)
             or (value.kind != 'descent' and value.drop_height is None))
        and (value.kind != "step" or value.source == "nearby" and value.subject is None)
        and (value.route_key is None or (value.subject is not None and valid_route_key(value.route_key)))
        and type(value.tracked_identity) is bool and (
            not value.tracked_identity or value.subject is not None
        )
        and (value.subject is None or (
            type(value.subject) is ApproachSubject
            and value.kind not in {"home", "trunk", "chest", "fixed", "step", "frontier"}
            and type(value.subject.entity_id) is int and 0 <= value.subject.entity_id < 2**53
            and type(value.subject.born_seq) is int and 0 < value.subject.born_seq <= value.seq
        ))
    )


def valid_approaches(values, observed_sequence=None):
    return type(values) is tuple and len(values) <= APPROACH_OFFER_LIMIT and all(
        valid_walk_destination(dest, observed_sequence) and dest.tracked_identity for dest in values
    ) and len({dest.subject for dest in values}) == len(values)


def valid_fixed_destinations(values, observed_sequence=None):
    return (
        type(values) is tuple and len(values) <= 8
        and all(valid_walk_destination(dest, observed_sequence) and dest.subject is None for dest in values)
        and len({dest.target for dest in values}) == len(values)
    )


@dataclass(frozen=True)
class ApproachOpening:
    body_epoch: int
    place: WalkDestination


@dataclass(frozen=True)
class WalkView:
    control: str
    observed_source: str | None = None
    observed_kind: str | None = None
    # Native-qualified telemetry is not part of offer identity or L1 display.
    origin_xz: tuple[float, float] | None = field(default=None, compare=False)
    direction_xz: tuple[float, float] | None = field(default=None, compare=False)
    destination: WalkDestination | None = None
    retreat_clearance: bool = False
    route_only: bool = False
    approaches: tuple[WalkDestination, ...] = ()
    frontiers: tuple[FrontierDirection, ...] = ()
    frontiers_checked: bool = False  # Explicitly empty is not a legacy one-lane grant.
    fixed_destinations: tuple[WalkDestination, ...] = ()

    @property
    def description(self) -> str:
        direction = _DIRECTIONS[self.control]
        if self.destination is not None:
            source = "LOOK" if self.destination.source == "look" else "通常知覚"
            if self.destination.kind == "descent":
                return f"確認できた着地点へ意図的に {self.destination.drop_height} ブロック降下する"
            if self.destination.kind == "step":
                return "確認できた隣の足場へ短く移動したい"
            if self.destination.kind == "home":
                return "以前眠れた場所へ戻りたい"
            if self.destination.subject is not None:
                return f"{source}で観測した同じ {self.destination.kind} を追って近づきたい"
            return f"{source}で {self.destination.kind} を観測した地点のそばまで移動したい"
        if self.observed_source is None:
            return f"{direction}へ少し進んで周囲を確かめたい"
        origin = "LOOK" if self.observed_source == "look" else "通常知覚"
        return f"{origin}で観測した {self.observed_kind} のほう（{direction}）へ少し進みたい"

    def view(self):
        info = {"direction": self.control}
        if self.route_only:
            info["route_only"] = True
        if self.observed_source is not None:
            info["observed"] = {"source": self.observed_source, "kind": self.observed_kind}
        if self.destination is not None:
            info["destination"] = dict(
                cell=self.destination.cell, source=self.destination.source, kind=self.destination.kind,
            )
            if self.destination.drop_height is not None:
                info["destination"]["drop_height"] = self.destination.drop_height
        return info


def _bounded_pair(value, bound):
    return type(value) is tuple and len(value) == 2 and all(
        type(v) in (int, float) and abs(v) <= bound for v in value
    )


def valid_frontier_position(position, *, surface=False):
    return (
        type(position) is tuple and len(position) == 3
        and _bounded_pair((position[0], position[2]), 29_999_980)
        and type(position[1]) in (int, float) and abs(position[1]) <= 2048
        and (surface is True or float(position[1]).is_integer())
    )


def retreat_gain(relative_xz, direction_xz):
    """Non-inward horizontal motion relative to a currently observed subject.

    A tangent is a valid local alternative: moving along it increases
    horizontal distance. Geometry is not a safety, route or threat proof.
    """
    if direction_xz is None or relative_xz is None:
        return None
    x, z = relative_xz
    dx, dz = direction_xz
    gain = -x * dx - z * dz
    return gain if gain >= -1e-8 and dx * dx + dz * dz > 1e-8 else None


def frontier_progress(origin, direction, position, *, surface=False):
    """Measured displacement from the selected direction, not path length."""
    if not (
        _bounded_pair(origin, 29_999_980) and _bounded_pair(direction, 1 + 1e-8)
        and abs(hypot(*direction) - 1) <= 1e-8
        and valid_frontier_position(position, surface=surface)
    ):
        return None
    dx, dz = position[0] - origin[0], position[2] - origin[1]
    return dx * direction[0] + dz * direction[1], hypot(dx, dz)


def frontier_arrived(progress):
    # Do not round or cap a measured overshoot into success. A safe
    # detour/height change is valid only inside the same horizontal envelope.
    return progress is not None and (
        FRONTIER_ARRIVAL_MIN <= progress[0] <= progress[1] + 1e-8
        and progress[0] <= FRONTIER_DISTANCE and progress[1] <= FRONTIER_DISTANCE
    )


def _valid_telemetry(view):
    origin, direction = view.origin_xz, view.direction_xz
    if origin is None and direction is None:
        return True
    return (
        _bounded_pair(origin, 30_000_000) and _bounded_pair(direction, 1 + 1e-8)
        and abs(hypot(*direction) - 1) <= 1e-8
    )


def valid_walk_view(view) -> bool:
    return (
        type(view) is WalkView
        and type(view.control) is str
        and view.control in _DIRECTIONS and _valid_telemetry(view)
        and type(view.retreat_clearance) is bool and type(view.route_only) is bool
        and (not view.retreat_clearance or (
            not view.route_only and view.origin_xz is not None and view.direction_xz is not None
        ))
        and (view.destination is None or valid_walk_destination(view.destination) and not view.destination.tracked_identity)
        and valid_approaches(view.approaches) and valid_fixed_destinations(view.fixed_destinations)
        and type(view.frontiers_checked) is bool
        and valid_frontiers(view.frontiers) and _frontier_vectors_match(view)
        and (
            (view.observed_source is None and view.observed_kind is None)
            or (
                view.observed_source in ("nearby", "look")
                and (view.observed_kind == "player" or observed_entity_kind(view.observed_kind))
            )
        )
    )
