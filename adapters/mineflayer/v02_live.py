"""Opt-in DEV Minecraft operations. Runtime.observe remains the sole native reader."""

import asyncio
import math
import re
import sqlite3
from collections import deque
from dataclasses import dataclass, replace

from relay_v02 import dev_trace as trace
from relay_v02.agro import AGRO_OPERATIONS, LEGACY_AGRO_OPERATIONS
from relay_v02.creation import CREATE_OPERATIONS, placement_product
from relay_v02.equipment import EQUIPMENT_OPERATIONS
from relay_v02.observations import (
    EnvironmentCell,
    observed_entity_kind,
    operation_ready,
    valid_value,
)
from relay_v02.perception import AttackCue, DamageEvent, NearbySubject, State
from relay_v02.persistence import joined_io
from relay_v02.plugins import (
    AttackPreflightRefusal,
    ChatReceipt,
    DestinationMoveReceipt,
    FrontierMoveReceipt,
    MoveRouteRefusal,
    ObservedReceipt,
    Receipt,
    ReflexMoveReceipt,
    TrackedMoveReceipt,
)
from relay_v02.route_construction import (
    MAX_TERRAIN_CHOICES,
    RouteObstruction,
    ShelterReview,
    TerrainChoice,
    diverse_shelter_choices,
)
from relay_v02.survival import REFLEX_OXYGEN_LIMIT
from relay_v02.walk import (
    MOVE_DESTINATION_RESULTS,
    WalkDestination,
    WalkView,
    frontier_arrived,
    frontier_compatible,
    frontier_progress,
    frontier_target,
    retreat_gain,
    valid_destination_target,
    valid_frontier_target,
    valid_move_intent_target,
)

from .danger_profile import mob_danger
from .process_session import MineflayerProcessError, NativeDisconnectReceipt, NativeShutdownReceipt
from .python_protocol import OBSERVED_STEPS, MineflayerObservation
from .v02_agro import agro_binding, qualified_view
from .v02_chat import PublicChat
from .v02_creation import (
    CREATION_MODES,
    creation_binding,
    creation_effect_evidence,
    creation_states,
)
from .v02_effects import (
    EffectJournal,
    StaleTarget,
    equipment_binding,
    equipment_view,
    food_binding,
    observe_pickup,
    perform_effect,
)
from .v02_gather import (
    dig_denials,
    dig_signatures,
    food_drop_offers,
    gather_binding,
    gather_bindings,
    gather_evidence,
    gather_inventory_states,
    gather_observed_targets,
    terrain_dig_source,
)
from .v02_home_corridor import CorridorProjection
from .v02_look import look_binding
from .v02_menu import MENU_EFFECTS, menu_binding, menu_states
from .v02_move import (
    CancelledBeforeDispatch,
    MoveHold,
    MoveJournal,
    NativeNotApplied,
    PreflightReadTimeout,
    StaleBeforeDispatch,
    StoppedBeforeDispatch,
    _fenced_io,
    dispatch_phase,
    issue_move_dev,
)
from .v02_native import BoundMove, NativeChannel
from .v02_observe import MineflayerObservationBody
from .v02_production import (
    current_productions,
    observed_carried_stock,
    production_states,
    registry_table_catalog,
    supported_productions,
)
from .v02_release import drop_binding, drop_states
from .v02_return import RouteFix, ShelterReturn
from .v02_sleep import available_bed, perform_sleep

# One bounded physical pause; never tied to an L1/L2 request or result.
_REST_PAUSE_SECONDS = 1.5
# Mineflayer.attack writes immediately; pace a repeated, positively witnessed
# hit against the same target before acquiring the new witness/reservation.
# This is a Body pacing policy, not proof of Minecraft server immunity ending.
_ATTACK_REPEAT_SECONDS = 1.0
_NEXT_PROBE_SECONDS = 1.5
# The independent Native continuous watchdog is 15s, not a host timing grant.
_DRIVE_WATCH_SECONDS = 17
_DRIVE_WATCH_INTERVAL = 0.15
_DRIVE_WATCH_MAX = 128


@dataclass(frozen=True)
class _NextStep:
    key: str
    epoch: int
    settled_source: int
    settled_sequence: int
    released: asyncio.Event
    destination: WalkDestination | None = None
    released_without_pose: bool = False


def _walk_place(row, target=None):
    if row is None or row.snapshot.footing is None or row.snapshot.footing.walk is None:
        return None
    walk = row.snapshot.footing.walk
    if target is None:
        return walk.destination
    return next((dest for dest in (*walk.approaches, *walk.fixed_destinations, walk.destination)
                 if dest is not None and dest.target == target), None)


def _subject_reached(row, dest):
    """Native-derived exact current pose; no coarse block-cell early arrival."""
    if dest.subject is None:
        return dest.reached(_observed_cell(row))
    p = row.snapshot.position
    subjects = tuple(e for e in row.snapshot.nearby_entities
                     if e.entity_id == dest.subject.entity_id and e.born_seq is not None)
    if not subjects and not dest.tracked_identity:
        return dest.reached(_observed_cell(row))  # Historical legacy snapshot.
    return any(e.born_seq == dest.subject.born_seq and e.name == dest.kind
               and math.floor(e.position.y) == math.floor(p.y)
               and math.dist((p.x, p.y, p.z), (e.position.x, e.position.y, e.position.z))
               <= (.8 if dest.kind == "item" else 3) for e in subjects)


def _surface_water(snapshot):
    water = snapshot.water_state
    return water is not None and water.in_water is True and water.submerged is False


def _surface_route(snapshot):
    step = snapshot.footing
    return (_surface_water(snapshot) and step is not None and step.walk is not None
            and step.walk.route_only and bool(step.walk.frontiers))


def _water_route_unconfirmed(snapshot):
    water = snapshot.water_state
    return water is not None and water.in_water is True and not _surface_route(snapshot)


def _same_surface_pose(before, after):
    # Match Native's bounded re-read of the same surface lane. This is a
    # pre-START witness only, never a relaxed STOP or arrival proof.
    return (before.x == after.x and before.z == after.z
            and math.floor(before.y) == math.floor(after.y)
            and abs(after.y - before.y) <= .25)


@dataclass(frozen=True)
class _FrontierRoute:
    target: str
    dx: float
    dz: float
    origin_xz: tuple[float, float]
    control: str
    surface: bool = False


def _frontier_route(row, target):
    step = None if row is None else row.snapshot.footing
    if (
        step is None or step.walk is None or step.issued or _water_route_unconfirmed(row.snapshot)
    ):
        return None
    p = row.snapshot.position
    for direction in step.walk.frontiers:
        if target == frontier_target(step.source_seq, direction.control):
            return _FrontierRoute(target, *direction.direction_xz, (p.x, p.z), direction.control,
                                  _surface_route(row.snapshot))
    if not step.walk.frontiers and not step.walk.frontiers_checked and target == frontier_target(step.source_seq) and frontier_compatible(
        step.walk.destination, step.walk.route_only,
    ):
        return _FrontierRoute(target, step.dx, step.dz, (p.x, p.z), step.control)
    return None


def _route_only(row):
    step = None if row is None else row.snapshot.footing
    return step is not None and step.walk is not None and step.walk.route_only


def _observed_cell(row):
    p = row.snapshot.position
    return math.floor(p.x), math.floor(p.y), math.floor(p.z)


class _Adjacent:
    """Consume one accepted physical grant, never rearm that grant."""

    def __init__(self, *, relative=False, retired_source=0):
        self.first = None
        self.spent = self.closed = False
        self.relative = relative
        self.retired_source = retired_source
        self._scope = None

    def _lost(self, row, reason):
        if self.first is not None:
            if self.relative and self.first.snapshot.footing.walk is not None and not self.spent:
                # An unissued proposal may disappear. A replacement must have
                # its own new source and pass admission from the beginning.
                source = self.first.snapshot.footing.source_seq
                self.retired_source = max(self.retired_source, source)
                self.first = None
                trace.emit("world.walk_grant", seq=row.seq, source_seq=source,
                           reason=reason, phase="RETIRED_UNISSUED")
            else:
                self.closed = True
                trace.emit("world.walk_grant", seq=row.seq,
                           source_seq=self.first.snapshot.footing.source_seq,
                           reason=reason, phase="CLOSED")

    def project(self, row):
        snapshot = row.snapshot
        witness, p = snapshot.footing, snapshot.position
        if self.closed or witness is not None and witness.source_seq <= self.retired_source:
            return None
        previous = self.first.snapshot.footing if self.first is not None else None
        if self._scope is not None and (row.session_id, snapshot.actor) != self._scope:
            self.closed = True
            trace.emit("world.walk_grant", seq=row.seq, reason="SCOPE_CHANGED", phase="CLOSED")
            return None
        if witness is None or _water_route_unconfirmed(snapshot) or (
            row.kind == "forcedMove"
            and (witness.walk is not None or (previous is not None and previous.walk is not None))
        ):
            self._lost(row, "FOOTING_WITHDRAWN" if witness is None else "POSE_UNCONFIRMED")
            return None
        if witness.walk is not None and not self.relative:
            self._lost(row, "INCOMPATIBLE_GRANT")
            return None
        if previous is not None and witness.source_seq != previous.source_seq:
            if not (
                self.relative and previous.walk is not None and witness.walk is not None
                and not self.spent and not witness.issued and witness.source_seq == row.seq
                and row.session_id == self.first.session_id and snapshot.actor == self.first.snapshot.actor
            ):
                self._lost(row, "SOURCE_MISMATCH")
                return None
            self._lost(row, "FRESH_SOURCE")
        if self.first is None:
            if (
                witness.source_seq != row.seq or witness.issued
                or (not float(p.y).is_integer() and not _surface_route(snapshot)) or abs(p.y) > 2048
                or max(abs(p.x), abs(p.z)) > 29_999_980
                or (witness.walk is None and (
                    abs((p.x % 1 - 0.5) * witness.dz - (p.z % 1 - 0.5) * witness.dx)
                    if self.relative else max(abs(p.x % 1 - 0.5), abs(p.z % 1 - 0.5))
                ) > 0.1)
            ):
                if witness.walk is None:
                    self.closed = True
                return None
            self.first = row
            self._scope = row.session_id, snapshot.actor
        origin = self.first.snapshot
        at = origin.position
        dx, dz = witness.dx, witness.dz
        if self.relative:
            x, z = p.x - at.x, p.z - at.z
        else:
            x, z = p.x - math.floor(at.x) - 0.5, p.z - math.floor(at.z) - 0.5
        same_surface = (_surface_route(origin) and _surface_route(snapshot) and not witness.issued
                        and _same_surface_pose(at, p))
        # An unstarted adaptive witness may change as current evidence changes.
        # A conflicting same-source proposal is never re-admitted. Retire it
        # and require a different, independently witnessed source rather than
        # permanently poisoning future unrelated choices. This does not apply
        # to direct legacy grants, issued/spent grants, actor or pose changes.
        if (self.relative and not self.spent and not witness.issued and p == at
                and origin.footing.walk is not None and witness.walk is not None
                and _surface_route(origin) == _surface_route(snapshot)
                and witness != origin.footing):
            self._lost(row, "UNISSUED_WITNESS_CHANGED")
            return None
        if (
            row.session_id != self.first.session_id or snapshot.actor != origin.actor
            or replace(witness, issued=False) != origin.footing
            or (p.y != at.y and not same_surface) or (_surface_route(origin) and not _surface_route(snapshot))
            or not -0.1 <= x * dx + z * dz <= 1.45
            or abs(x * dz - z * dx) > 0.1
            or not witness.issued and p != at and not same_surface or witness.issued and not self.spent
        ):
            self.closed = True
            trace.emit("world.walk_grant", seq=row.seq, source_seq=witness.source_seq,
                       reason="WITNESS_MISMATCH", phase="CLOSED")
            return None
        if self.spent and not witness.issued:
            return None  # Queued pre-START frames cannot rearm a spent grant.
        destination = f"step:{witness.source_seq}"
        if witness.walk is not None:
            # Only bounded local progress is credited. A nearby or LOOK
            # subject suggested a direction, not a promised destination.
            remaining = max(0.0, 1 - (x * dx + z * dz))
            return RouteFix(row.session_id, row.seq, destination, witness.control, remaining, None, False)
        remaining = math.hypot(dx - x, dz - z)
        arrived = remaining <= 0.45
        if self.relative:
            entered = (math.floor(p.x), math.floor(p.z))
            arrived = arrived and entered == (math.floor(at.x) + dx, math.floor(at.z) + dz)
        return RouteFix(row.session_id, row.seq, destination, "forward", remaining, None, arrived)


def _local_registry(snapshot):
    """Independent positive current rows; completeness is a separate fact."""
    actor, rows, coverage = snapshot.actor, snapshot.nearby_entities, snapshot.nearby_entities_coverage
    p = snapshot.position
    origin = (p.x, p.y, p.z)
    axes = ("PositionX", "PositionY", "PositionZ")
    if actor is None or not all(
        math.isfinite(v) and valid_value(axis, math.floor(v))
        for axis, v in zip(axes, origin, strict=True)
    ):
        return None, False
    radius = coverage.max_distance
    valid_ids = {entity.entity_id for entity in rows
                 if sum(other.entity_id == entity.entity_id for other in rows) == 1}
    positive = []
    for entity in rows:
        relative = (entity.position.x - p.x, entity.position.y - p.y, entity.position.z - p.z)
        distance = math.hypot(*relative)
        if (
            entity.entity_id == actor.entity_id or entity.entity_id not in valid_ids
            or type(entity.entity_id) is not int or not 0 <= entity.entity_id < 2**53
            # Explicit older births are not positive current observations.
            # Zero/None can still carry anonymous/legacy geometric observations.
            or 0 < (getattr(entity, "born_seq", 0) or 0) < actor.spawn_seq
            or not all(math.isfinite(x) for x in relative)
            or distance > radius or entity.distance > radius
            or not math.isclose(distance, entity.distance, rel_tol=1e-8, abs_tol=1e-8)
        ):
            continue
        positive.append((entity, relative))
    complete = (
        snapshot.nearby_ready and not coverage.truncated
        and len(positive) == coverage.candidate_count == len(rows)
    )
    return tuple(positive), complete


def _location(snapshot):
    """SIM59 current native block cells. No home, heading or route inference."""
    p = snapshot.position
    axes = ("PositionX", "PositionY", "PositionZ")
    xyz = (p.x, p.y, p.z)
    cells = tuple(map(math.floor, xyz))
    valid = snapshot.actor is not None and all(
        valid_value(k, v) for k, v in zip(axes, cells, strict=True)
    )
    for kind, cell in zip(axes, cells, strict=True):
        yield State(kind, cell if valid else None)
    local, complete = _local_registry(snapshot)
    yield State("NearbyCount", len(local) if complete else None)


def _observed_entity_kinds(snapshot, location):
    # Positive kind observations survive incomplete coverage; no inferred absence.
    local, _complete = _local_registry(snapshot)
    return tuple(dict.fromkeys(
        row.name for row, _ in local or ()
        if row.entity_type not in (None, "unknown", "player") and observed_entity_kind(row.name)
    ))


def _observed_player_presence(snapshot, location):
    # Presence is independently positive; absence needs complete current coverage.
    local, complete = _local_registry(snapshot)
    rows = tuple(row for row, _ in local or ())
    if any(row.entity_type == "player" for row in rows):
        return True
    # Pinned Mineflayer's unclassified spawn is type "other", name "unknown".
    # Other known rows (e.g. an item) cannot stand in for a player.
    if not complete or any(
        row.entity_type in (None, "unknown")
        or (row.entity_type == "other" and row.name in (None, "unknown"))
        for row in rows
    ):
        return None
    return False


def _nearby_subjects(row):
    """Project positive current facts without interpreting partial omission."""
    snapshot = row.snapshot
    local, complete = _local_registry(snapshot)
    if local is None:
        return None, None, None
    actor = snapshot.actor
    subjects = []
    for entity, relative in local:
        born = entity.born_seq
        # Never turn an absent/zero/old birth into a concrete incarnation.
        if born is None or not actor.spawn_seq <= born <= row.seq:
            born = None
        kind = ("player" if entity.entity_type == "player" else
                entity.name if observed_entity_kind(entity.name) else None)
        subjects.append(NearbySubject(
            entity.entity_id, born, kind, relative,
            mob_danger(entity.name, entity.entity_type), entity.entity_type == "projectile",
        ))
    return tuple(subjects), complete, snapshot.nearby_entities_coverage.max_distance


def _subject_pose(row, sample):
    """Current exact body pose paired with independently received World scope."""
    if sample[0] is None:
        return None, None
    snapshot = row.snapshot
    p = snapshot.position
    origin = (p.x, p.y, p.z)
    if not all(math.isfinite(v) and valid_value(axis, math.floor(v))
               for axis, v in zip(("PositionX", "PositionY", "PositionZ"), origin, strict=True)):
        return None, None
    scopes = {cell.key[:2] for cell in snapshot.environment_cells}
    for witness in (snapshot.observed_objects, snapshot.look_focus):
        if witness is not None:
            scopes.add(witness.scope)
    if len(scopes) != 1:
        return None, None
    scope, = scopes
    return origin, scope


def _nearby_threat(row, sample=None):
    # Legacy compatibility fact only: presence of a potential-danger hint.
    # No species-specific caution radius, aggression or attack authority.
    subjects, complete, _radius = _nearby_subjects(row) if sample is None else sample
    if subjects is None:
        return None
    if any(subject.danger_hint is True for subject in subjects):
        return 1
    if not complete or any(subject.danger_hint is None for subject in subjects):
        return None
    return 0


def _retreat_clearance(snapshot, step):
    """Positive local relative geometry, independent of a subjective risk radius."""
    rows = snapshot.nearby_entities
    if (
        not snapshot.nearby_ready or snapshot.nearby_entities_coverage.truncated
        or snapshot.nearby_entities_coverage.candidate_count != len(rows)
    ):
        return False
    origin = snapshot.position
    # Use the same non-inward geometry as Self for a short direct lane.
    # This is not selection of an enemy: Self still binds its current danger
    # subject in the retreat callback. Independent frontiers never borrow
    # this primary-lane predicate.
    return any(retreat_gain(
        (entity.position.x - origin.x, entity.position.z - origin.z), (step.dx, step.dz),
    ) is not None for entity in rows)


def _correlated_terrain_readback(before, after, operation, target):
    """An independently observed exact cell, not a receipt or action permit."""
    if (before is None or after.kind != "probe" or before.kind != "probe"
            or before.session_id != after.session_id or before.seq >= after.seq
            or before.snapshot.actor is None or before.snapshot.actor != after.snapshot.actor
            or after.snapshot.health <= 0 or before.request_id is None
            or not before.request_id.endswith(":before") or after.request_id is None
            or re.fullmatch(re.escape(before.request_id[:-7]) + r":after:[0-9]+", after.request_id) is None):
        return None
    snap = after.snapshot
    if operation == "DIG":
        evidence = gather_evidence(operation, target, before, after)
        if evidence is None or snap.gather is None:
            return None
        scope, cell, material = (snap.gather.level, snap.gather.epoch), tuple(evidence["block"]), "air"
    elif operation == "PLACE":
        evidence = creation_effect_evidence(operation, target, before, after)
        if evidence is None or snap.creation is None or snap.creation.readback is None:
            return None
        place = snap.creation.readback.cell
        material = placement_product(target)
        if place is None or material is None:
            return None
        scope, cell = (place.level, place.epoch), (place.x, place.y, place.z)
    else:
        return None
    # Refuse conflicting current real observations, even when the effect
    # witness was otherwise syntactically correct.
    objects = snap.observed_objects
    if objects is not None and (objects.scope != scope or any(
            block.key[:3] == cell and block.block != material for block in objects.current_blocks)):
        return None
    if (any(row.key[:2] != scope or row.key[2:] == cell and
            ((row.kind == "air") != (material == "air")) for row in snap.environment_cells)
            or any(item is not None and item.scope != scope for item in (after.shelter_geometry, snap.look_focus))):
        return None
    if snap.creation is not None and material != "air" and any(
            (site.level, site.epoch, site.x, site.y, site.z) == (*scope, *cell)
            for site in snap.creation.offered_sites):
        return None
    return EnvironmentCell(*scope, *cell, material)


class LiveBody(MineflayerObservationBody):
    """Requires explicit authority and a pre-provisioned per-Self journal."""

    bounded_native_operations = True

    def __init__(self, config, *, journal: MoveJournal | None, operations, route=None, **kwargs):
        super().__init__(config, allow_respawn=True, **kwargs)
        if (
            not isinstance(operations, frozenset)
            or (not operations and config.chat == "off")
            or not operations <= {
                "MOVE", "EAT", "ATTACK", "REST", "DIG", "ACQUIRE", "SLEEP", "DROP", "LOOK",
                *CREATE_OPERATIONS, *EQUIPMENT_OPERATIONS, *AGRO_OPERATIONS, *MENU_EFFECTS,
            }
            or (operations & CREATE_OPERATIONS) != CREATION_MODES[config.creation]
            or bool(operations & MENU_EFFECTS.keys()) != config.menu
        ):
            raise ValueError("explicit supported DEV operations required")
        if config.port == 25565 or (operations and not isinstance(journal, MoveJournal)):
            raise ValueError("isolated non-default server and journal required")
        if route is not None and config.life_view == "paper_home_v1":
            raise ValueError("cannot combine separate shelter observation sources")
        self._corridor = None
        self._observed_steps = config.move == OBSERVED_STEPS
        self._next_step: _NextStep | None = None
        self._adjacent = (
            _Adjacent(relative=self._observed_steps)
            if config.move in ("adjacent_once", OBSERVED_STEPS) else None
        )
        if config.move == "home_corridor":
            if type(route) is not CorridorProjection or operations != frozenset({"MOVE"}):
                raise ValueError("home corridor requires an exclusive owner binding")
            self._corridor, route = route, None
        if self._adjacent is not None:
            if "MOVE" not in operations or route is not None:
                raise ValueError("adjacent_once requires exclusive MOVE observation source")
        elif self._corridor is None and (route is not None or "MOVE" in operations) and (
            type(route) is not ShelterReturn
        ):
            raise ValueError("MOVE requires an owner-bound return source")
        gathered = operations & {"DIG", "ACQUIRE"}
        scope = {frozenset(): "off", frozenset({"DIG"}): "dig",
                 frozenset({"ACQUIRE"}): "acquire", frozenset({"DIG", "ACQUIRE"}): "both"}
        if config.gather != scope[gathered]:
            raise ValueError("gather operation/adapter mismatch")
        if operations & EQUIPMENT_OPERATIONS != (EQUIPMENT_OPERATIONS if config.equipment else frozenset()):
            raise ValueError("equipment operation/adapter mismatch")
        if (operations & AGRO_OPERATIONS) not in ((LEGACY_AGRO_OPERATIONS, AGRO_OPERATIONS) if config.agro else (frozenset(),)):
            raise ValueError("agriculture operation/adapter mismatch")
        if ("SLEEP" in operations) != config.sleep:
            raise ValueError("SLEEP operation requires explicit sleep authorization")
        if ("DROP" in operations) != config.release:
            raise ValueError("DROP operation requires explicit release authorization")
        if ("LOOK" in operations) != config.look:
            raise ValueError("LOOK operation requires explicit LOOK authorization")
        if operations & {"EAT", "ATTACK", "DIG", "SLEEP", "DROP", "LOOK", *CREATE_OPERATIONS, *EQUIPMENT_OPERATIONS, *AGRO_OPERATIONS, *MENU_EFFECTS} and not isinstance(journal, EffectJournal):
            raise ValueError("checked effects require an extended WorldBody journal")
        self.operations, self.journal, self.route = operations, journal, route
        self._production_rules = supported_productions(operations, config.menu_extended)
        self._production_catalog = registry_table_catalog() if config.menu_extended and "TABLE_CRAFT" in operations else None
        self.chat = None if config.chat == "off" else PublicChat(config.chat)
        self._position = None
        self._resting = self._stationary = False
        self._rest_health = None
        self._interrupt = asyncio.Event()
        self._rest_done = asyncio.Event()
        self._rest_done.set()
        self.channel = self._raw = self._fix = self._probe_fix = None
        self._busy = self._hold = False
        self._preflight_wait = None
        # A HOLD caused by an owned operation is distinct from transport or
        # persistence faults. Only the former may be retired with exact old
        # body authority evidence; merely seeing a healthy spawn is not proof.
        self._held_operation = self._last_body_actor = self._death = None
        self._pending_effect_release = None
        # Preserve exactly the last admitted operation's scope separately
        # from live retirement eligibility. A transport fault must still
        # invalidate all live proof, but it cannot erase the owner of its
        # durable old reservation before the concrete child is joined.
        self._terminal_operation = None
        self._retirement = None
        self._action_stopping = None
        self._pickup_attempts = deque(maxlen=16)
        self._attack_repeat = None
        self._active_destination = None
        self._move_interrupt_owner = None
        self._route_obstruction = None
        self._route_actor = None
        self._idle_route_obstruction = self._last_walk_qualification = self._last_local_coverage = None
        self._terrain_owner = self._terrain_before = None

    def bind_action_stop(self, is_stopping):
        """Bind the Runtime effect stop token; it cannot grant an operation."""
        if self._action_stopping is not None or not callable(is_stopping):
            raise ValueError("invalid action stop binding")
        self._action_stopping = is_stopping

    def drain_operation_on_stop(self, operation):
        """Only a bound, stopping owner can drain an already started ordinary run.

        No additional operation is authorized. Native sends remain fenced by
        the same stop token; existing bounded observations own settlement.
        """
        # MOVE and SLEEP already have a cooperative release; a sent atomic
        # hit/consume can close its bounded receipt. Other cancellable effects
        # retain their existing explicit cancel/HOLD path.
        return (self._stopping_effects() and operation in self.operations
                and operation in {"MOVE", "SWIM", "SLEEP", "ATTACK", "EAT", "BRACE"})

    @property
    def native_session(self):
        return self.channel.session if self.channel is not None and self.channel.live else None

    async def connect(self, self_id, session_id):
        if self.journal is not None:
            if self.journal.self_id != self_id:
                raise MoveHold("foreign WorldBody journal")
            if not await joined_io(self.journal.ready):
                raise MoveHold("previous native operation unresolved")
        await super().connect(self_id, session_id)
        if (self._observed_steps and "MOVE" in self.operations and isinstance(self.journal, EffectJournal)
                and self._raw is not None and self._raw.snapshot.water_state is not None):
            self.operations = self.operations | {"SWIM"}
        if (self.config.version == "1.21.8" and self._observed_steps
                and isinstance(self.journal, EffectJournal) and self._raw is not None
                and self._raw.snapshot.defense_supported):
            self.operations = self.operations | {"BRACE"}
        if self.chat is not None and self.chat.enabled:
            return self.operations | {"CHAT"}
        return self.operations

    def _speech(self, event):
        if self.chat is None or not self.channel.live:
            raise ConnectionError("chat outside the current attachment")
        return self.chat.offer(self._identity[1], self.channel.epoch, event)

    @property
    def talk_enabled(self):
        return self.chat is not None and self.chat.enabled

    talk_max_segments = 1
    chat_visibility = "PUBLIC"

    def talk_available(self, binding):
        return self.chat is not None and self._connected and self.chat.talk_available(self.channel, binding)

    def begin_talk(self, binding, parent):
        return (self.talk_available(binding) and self._identity == (parent.self_id, parent.session_id)
                and parent.session_id == binding.session_id and self.chat.begin_talk(self.channel, binding, parent))

    def talk_current(self, binding, parent):
        return self.chat is not None and self.chat.talk_current(self.channel, binding, parent)

    def decline_chat(self, binding):
        return self.chat is not None and self.chat.decline_chat(self.channel, binding)

    def end_talk(self, binding, parent):
        return self.chat is not None and self.chat.end_talk(binding, parent)

    async def send_talk_segment(self, binding, text, ref, *, parent, ordinal, expression=None):
        if (expression is not None or self.chat is None or not self._connected
                or self._identity != (ref.self_id, ref.session_id)):
            return ChatReceipt(ref, binding, "REJECTED")
        return await self.chat.send_talk_segment(self.channel, binding, text, ref, parent=parent, ordinal=ordinal)

    async def send_chat(self, binding, text, ref):
        if (
            self.chat is None
            or not self._connected
            or self._identity != (ref.self_id, ref.session_id)
            or binding.session_id != ref.session_id
        ):
            return ChatReceipt(ref, binding, "REJECTED")
        return await self.chat.send(self.channel, binding, text, ref)

    async def _read_native(self):
        if self.channel is None:
            self.channel = NativeChannel(self._session, self.chat)
        self._raw = await self.channel.read()
        return self._raw

    def _item_collection(self, event):
        if not self.channel.matches_damage(event):
            return None
        snapshot = self.channel.latest.snapshot
        objects = snapshot.observed_objects
        scope = objects.scope if objects is not None else (
            snapshot.look_focus.scope if snapshot.look_focus is not None else None)
        return event.fact if scope == (event.fact.level, event.fact.epoch) else None

    def _attack_cue(self, event):
        if self.config.version != "1.21.8" or not self.channel.matches_damage(event):
            return None
        source = event.source_entity_id, event.source_seen_since
        subjects, _complete, _radius = _nearby_subjects(self.channel.latest)
        if subjects is not None and any((row.entity_id, row.born_seq) == source
                                        and (event.signal != "INCOMING_OBJECT" or row.projectile)
                                        for row in subjects):
            if event.signal != "SWING" and _subject_pose(self.channel.latest, (subjects, _complete, _radius))[1] is None:
                return None
            return AttackCue(*source, signal=event.signal, toward_self=event.toward_self)
        return None

    def _damage(self, event):
        if self.config.version != "1.21.8" or not self.channel.matches_damage(event):
            return None
        source = event.source_entity_id, event.source_seen_since
        if source[0] is None or source[1] is None:
            return DamageEvent()
        # The last accepted raw body frame corroborates identity only.
        # Never carry its old distance into this damage-only occurrence.
        latest = self.channel.latest
        subjects, _complete, _radius = _nearby_subjects(latest)
        if subjects is not None and any(
            (row.entity_id, row.born_seq) == source for row in subjects
        ):
            return DamageEvent(*source)
        # Compatibility with legacy pre-birth Native fixtures.
        if source == (self.channel.mob, self.channel.mob_since) and any(
            entity.entity_id == source[0] and entity.born_seq is None
            for entity in latest.snapshot.nearby_entities
        ):
            return DamageEvent(*source)
        return DamageEvent()

    async def observe(self):
        try:
            frame = await super().observe()
        except ConnectionError:
            # A rejected body can fail the fence before channel.accept().
            # The body-binding/transport fault is independent of whether
            # an individual pending operation was definitely unissued.
            self._hold = True
            self._held_operation = None
            if self.channel is not None:
                self.channel.invalidate()
            raise
        if frame.speech or frame.damage is not None or frame.attack_cue is not None or frame.item_collection is not None:
            if frame.damage is not None and self._resting:
                self._interrupt.set()  # actual damage event, not inferred fear
            return frame
        self._fix = None
        if frame.body_change == "DIED":
            row = self._raw
            self._retirement = None
            self._death = (
                (row.session_id, row.snapshot.actor, row.seq)
                if isinstance(row, MineflayerObservation) and row.kind == "death"
                and row.snapshot.actor is not None and row.snapshot.actor == self._last_body_actor
                else None
            )
            self._last_body_actor = None
            self._terrain_owner = self._terrain_before = None
            self._pickup_attempts.clear()
            self._route_obstruction = self._route_actor = None
            self._idle_route_obstruction = self._last_walk_qualification = self._last_local_coverage = None
            self._attack_repeat = None
            self._probe_fix = self._position = self._rest_health = None
            self._stationary = False
            if self._adjacent is not None:
                self._adjacent.closed = True
            if self._corridor is not None:
                self._corridor.retire()
            self._interrupt.set()
            return frame
        row = self._raw
        if not isinstance(row, MineflayerObservation) or row.seq != frame.sequence:
            raise MoveHold("observation mismatch")
        self.channel.accept(row)
        pending = self._preflight_wait
        if pending is not None and (pending[0] != self.channel.epoch or row.seq > pending[1]):
            self._preflight_wait = None
        terrain_readback = None
        owner = self._terrain_owner
        if (owner is not None and self._busy and not self._hold and frame.body_change is None
                and owner[3] == self.channel.epoch and row.kind == "probe"):
            request, operation, target, _ = owner
            if row.request_id == f"{request}:before":
                self._terrain_before = row
            elif row.request_id is not None and row.request_id.startswith(f"{request}:after:"):
                terrain_readback = _correlated_terrain_readback(self._terrain_before, row, operation, target)
                if terrain_readback is not None:
                    self._terrain_before = None  # The same readback never advances a plan twice.
        self._last_body_actor = row.snapshot.actor
        if frame.body_change == "RESTORED":
            # A synchronized new body does not inherit a consumed walking
            # grant or the last body's short-lived wayfinding state. Legacy
            # one-use fixtures retain their own explicit closure contract.
            if self._observed_steps:
                self._adjacent = _Adjacent(relative=True)
            old = row.snapshot.retired_body
            if old is not None and self._death == (row.session_id, old.actor, old.death_seq):
                self._retirement = row
            self._death = None
        await self._recover_retired_body()
        await self._recover_retired_effect(row)
        followup = self._next_step
        if followup is not None and row.kind == "probe" and row.request_id == followup.key:
            # accept() resolves the read to its owner. Let the completed body
            # operation return before the reader publishes a new L1 option.
            if followup.destination is None or followup.released_without_pose:
                await followup.released.wait()
            if (
                self.channel.live and self.channel.epoch == followup.epoch
                and not self._hold and not self._stopping_effects()
                and row.seq > followup.settled_sequence
            ):
                grant = _Adjacent(relative=True, retired_source=followup.settled_source)
                if followup.destination is None or row.snapshot.destination_status is not None:
                    # Only the linked settled read retires the prior drive's
                    # grant. next_walk is diagnostic, never an opening.
                    # Ordinary subsequent observations may qualify anew.
                    self._adjacent = grant
        bound = row.snapshot.actor is not None
        nearby = bound and row.snapshot.nearby_ready
        location = tuple(_location(row.snapshot))
        subjects = _nearby_subjects(row)
        subject_origin, subject_scope = _subject_pose(row, subjects)
        coverage = (nearby, subjects[1], subjects[0] is not None and bool(subjects[0]),
                    subject_origin is not None)
        if coverage != self._last_local_coverage:
            self._last_local_coverage = coverage
            trace.emit("world.local_coverage", seq=row.seq, nearby_ready=coverage[0],
                       complete=coverage[1], positive_rows=len(subjects[0] or ()),
                       scoped_pose=coverage[3])
        extra = [
            State("HandReady", 1 if bound and row.snapshot.hand_ready else None),
            State("NearbyReady", 1 if nearby else None),
            *location,
        ]
        if bound and self.operations & MENU_EFFECTS.keys():
            extra.extend(menu_states(row))
        if bound and self.operations & CREATE_OPERATIONS:
            extra.extend(creation_states(row.snapshot))
        if "DROP" in self.operations:
            extra.extend(drop_states(row))
        production_rules = current_productions(row.snapshot, self._production_rules) if bound and frame.body_change != "DIED" else ()
        if production_rules:
            extra.extend(production_states(row.snapshot, production_rules, frame.percepts + tuple(extra)))
        if "ACQUIRE" in self.operations:
            extra.extend(gather_inventory_states(row.snapshot, frame.percepts + tuple(extra)))
        mob = self.channel.mob
        danger = None
        if self.operations & {"REST", "ATTACK", "SLEEP", "CRAFT", "HARVEST"} or (
            self._observed_steps and "MOVE" in self.operations
        ):
            # Legacy scalar is only the current native potential-danger hint.
            danger = _nearby_threat(row, subjects)
            extra.append(State("Threat", danger))
        if "ATTACK" in self.operations:
            extra.extend(
                (
                    State("HostileInReach", int(mob is not None) if danger is not None else None),
                    State("HostileEntity", mob),
                    State("HostileSeenSince", self.channel.mob_since),
                )
            )
        previous_health = self._rest_health
        if self.operations & {"REST", "SLEEP"} or row.snapshot.walk_intents:
            current = row.snapshot.position
            self._stationary = current == self._position
            if self._resting and (
                not self._stationary
                or row.snapshot.health < self._rest_health
            ):
                self._interrupt.set()
            extra.append(
                State("Stationary", int(self._stationary) if self._position is not None else None)
            )
            self._position = current
            self._rest_health = row.snapshot.health
            if "REST" in self.operations:
                extra.append(State("Resting", int(self._resting and not self._interrupt.is_set())))
        if "SLEEP" in self.operations:
            view = row.sleep
            sleeping = view.sleeping if view else None
            cell = (view.at if sleeping else view.bed) if view else None
            extra.append(State("Sleeping", int(sleeping) if sleeping is not None else None))
            extra.append(State("SleepSafe", None if not bound or view is None else int(
                view.safe and not self._hold and not self._stopping_effects()
                and (previous_health is None or row.snapshot.health >= previous_health)
            )))
            extra.extend(State(f"Bed{axis}", cell[i] if cell else None)
                         for i, axis in enumerate("XYZ"))
        direction = walk = None
        if self._adjacent is not None:
            self._fix = self._adjacent.project(row)
            if row.kind == "probe":
                self._probe_fix = self._fix
            step = row.snapshot.footing if self._fix is not None else None
            source = step.source_seq if step is not None else None
            if step is not None and not self._adjacent.spent and not self._fix.arrived:
                if step.walk is None:
                    direction = (step.dx, step.dz)
                elif not self._hold and not self._stopping_effects() and frame.body_change is None:
                    sight = step.walk.observed
                    walk = WalkView(
                        step.control, sight.source if sight else None, sight.kind if sight else None,
                        origin_xz=(row.snapshot.position.x, row.snapshot.position.z),
                        direction_xz=(step.dx, step.dz), destination=step.walk.destination,
                        retreat_clearance=(not step.walk.route_only
                                           and _retreat_clearance(row.snapshot, step)),
                        route_only=step.walk.route_only,
                        approaches=step.walk.approaches, frontiers=step.walk.frontiers,
                        frontiers_checked=step.walk.frontiers_checked,
                        fixed_destinations=step.walk.fixed_destinations,
                    )
                    # Preserve exact cardinal inspection only where the
                    # same real lane qualifies; never round a diagonal to an anchor.
                    cardinal = round(step.dx), round(step.dz)
                    if not step.walk.route_only and sum(map(abs, cardinal)) == 1 and all(
                        abs(actual - rounded) <= 1e-8
                        for actual, rounded in zip((step.dx, step.dz), cardinal, strict=True)
                    ):
                        direction = cardinal
                else:
                    source = None
            if self._active_destination is not None:
                # Continuation grants belong only to the owning MOVE. They
                # are not other SELECT choices or authority for inspection.
                source = walk = direction = None
            extra.extend((
                State("StepTarget", source),
                State("StepOpen", int(not self._adjacent.spent) if source is not None else None),
                State("AtStep", int(self._fix.arrived) if self._fix is not None else None),
            ))
        elif self._corridor is not None:
            self._fix = self._corridor.project(row, clock_current=self._clock_current)
            if row.kind == "probe":
                self._probe_fix = self._fix
            extra.extend(self._corridor.states(row, self._fix))
        elif self.route is not None:
            self._fix = self.route.project(row, clock_current=self._clock_current)
            if row.kind == "probe":
                self._probe_fix = self._fix
            extra.extend(
                (
                    State(
                        "ReturnMargin", self._fix.return_margin if self._fix is not None else None
                    ),
                    State("AtShelter", int(self._fix.arrived) if self._fix is not None else None),
                )
            )
        offers, gather_kinds, terrain_digs = [], [], []
        food_offers = ()
        if not self._hold and not self._stopping_effects():
            for operation in ("DIG", "ACQUIRE"):
                if operation in self.operations:
                    for ref, cell, kind in gather_bindings(operation, row, excluded=self._pickup_attempts):
                        offers.append((operation, ref))
                        gather_kinds.append((ref, kind))
                        if operation == "DIG" and terrain_dig_source(row, cell, kind):
                            terrain_digs.append((ref, cell, kind))
            if "ACQUIRE" in self.operations:
                food_offers = tuple((item, target) for item, target in food_drop_offers(row)
                                    if target not in self._pickup_attempts)
        terminal = row.snapshot.destination_status
        tracked = self._active_destination
        arrival = terminal.subject if terminal is not None else None
        observed_arrival = (
            (terminal.target, arrival)
            if arrival is not None and isinstance(tracked, WalkDestination)
            and tracked.subject == arrival.subject and terminal.target == tracked.target
            and any(e.entity_id == arrival.entity_id and e.name == tracked.kind
                    for e in row.snapshot.nearby_entities)
            else None
        )
        collected = terminal.collection if terminal is not None else None
        observed_collection = (
            (terminal.target, collected)
            if collected is not None and isinstance(tracked, WalkDestination)
            and tracked.kind == "item" and tracked.subject == collected.subject
            and terminal.target == tracked.target and row.request_id and row.request_id.endswith(":next")
            else None
        )
        p = row.snapshot.position
        frontier_pose = (p.x, p.y, p.z)
        frontier_observation = (
            (terminal.target, frontier_pose)
            if terminal is not None and terminal.status == "ARRIVED"
            and isinstance(tracked, _FrontierRoute) and tracked.target == terminal.target
            and row.request_id and row.request_id.endswith(":next")
            and frontier_arrived(frontier_progress(
                tracked.origin_xz, (tracked.dx, tracked.dz), frontier_pose,
                surface=_surface_water(row.snapshot),
            ))
            else None
        )
        # A correlated stopped MOVE can inform terrain review. NO_ROUTE is
        # an unresolved route observation (the MOVE assessment is uncertain);
        # a current independently offered edit can still be considered. None
        # of these observations certifies that the whole direction is closed.
        objects = row.snapshot.observed_objects
        scope = (objects.scope if objects is not None else
                 row.snapshot.look_focus.scope if row.snapshot.look_focus is not None else None)
        cell = _observed_cell(row)
        if (not bound or frame.body_change is not None or not nearby or self._hold
                or self._stopping_effects() or scope is None
                or self._route_actor != row.snapshot.actor or (self._route_obstruction is not None
                and (self._route_obstruction.scope != scope or self._route_obstruction.cell != cell
                     or row.snapshot.footing is not None and (
                         self._route_obstruction.observed_at is None
                         or terrain_readback is not None and terrain_readback.key[:2] == scope)))):
            self._route_obstruction = None
        if (bound and nearby and scope is not None and not self._hold and not self._stopping_effects()
                and frame.body_change is None and tracked is not None and terminal is not None
                and followup is not None and row.request_id == followup.key
                and not followup.released_without_pose and row.seq > followup.settled_sequence
                and terminal.target == tracked.target and terminal.status == "BLOCKED"
                and terminal.cause in {"NO_ROUTE", "SUPPORT", "FOOT_CLEARANCE", "HEAD_CLEARANCE", "JUMP_CLEARANCE"}):
            # The frontier's world heading is the requested travel direction,
            # not proof of the exact obstacle face on a detoured path.
            heading = (tuple(round(v * 1000) for v in (tracked.dx, tracked.dz))
                       if isinstance(tracked, _FrontierRoute) else None)
            if cell is not None:
                previous = self._route_obstruction
                key = scope, cell, terminal.cause, heading
                if previous is None or key != (previous.scope, previous.cell, previous.reason, previous.heading):
                    self._route_actor = row.snapshot.actor
                    self._route_obstruction = RouteObstruction(
                        scope, cell, frame.sequence, reason=terminal.cause, heading=heading,
                        next_walk=terminal.next_walk or "UNKNOWN", observed_at=frame.observed_at,
                    )
        # The current ordinary Native qualification can independently
        # observe a dead end without first attempting a MOVE. Omission,
        # an unqualified stance, or withdrawal of a proposal is not a dead
        # end observation. No synthetic target or movement authority follows.
        qualification = row.snapshot.walk_qualification
        if qualification != self._last_walk_qualification:
            self._last_walk_qualification = qualification
            if qualification is not None:
                trace.emit("world.walk_qualification", seq=row.seq, reason=qualification)
        move_intents = (
            row.snapshot.walk_intents
            if (self.supports_frontier_move and nearby and subject_origin is not None
                and subject_scope is not None and self._stationary and frame.body_change is None
                and not self._hold and not self._stopping_effects() and not self._resting
                and self._active_destination is None
                and (row.snapshot.footing is None or not row.snapshot.footing.issued))
            else ()
        )
        # Direction status/material changes are normal observation changes.
        # Temporary absence does not consume or invent an episode.
        idle_key = (row.session_id, row.snapshot.actor, scope, cell, tuple(row.meaning for row in move_intents))
        idle = self._idle_route_obstruction
        idle_ready = (bound and nearby and scope is not None and cell is not None
                      and frame.body_change is None and not self._hold
                      and not self._stopping_effects() and not self._resting
                      and not self._busy and tracked is None and terminal is None)
        if (not bound or frame.body_change is not None
                or idle is not None and scope is not None and idle[0] != idle_key
                or row.snapshot.footing is not None or terrain_readback is not None):
            self._idle_route_obstruction = idle = None
        current_no_lane = idle_ready and qualification == "NO_LANE" and row.snapshot.footing is None
        current_unresolved = (idle_ready and qualification == "ROUTE_UNKNOWN" and bool(move_intents)
                              and any(item.status == "UNKNOWN" for item in move_intents))
        # Explicit unresolved directional evidence admits the existing review
        # and positive terrain alternatives; omission of a grant alone does not.
        if (current_no_lane or current_unresolved) and idle is None:
            idle = self._idle_route_obstruction = (idle_key, RouteObstruction(
                scope, cell, frame.sequence, observed_at=frame.observed_at,
                reason="ROUTE_UNKNOWN" if current_unresolved else "NO_ROUTE",
                next_walk="UNKNOWN" if current_unresolved else "NO_LANE", directions=move_intents,
            ))
        if (current_no_lane or current_unresolved) and idle[1].directions != move_intents:
            # Exact vector readback can change within the same material key;
            # update the observation without creating a new cognitive episode.
            idle = self._idle_route_obstruction = (idle_key, replace(idle[1], directions=move_intents))
        obstruction = ((idle[1] if (current_no_lane or current_unresolved) else None)
                       or self._route_obstruction)
        terrain_choices = []
        if obstruction is not None and row.snapshot.hand_ready:
            terrain_choices.extend(TerrainChoice("DIG", ref, loc, kind, obstruction)
                                   for ref, loc, kind in terrain_digs)
            if "PLACE" in self.operations and row.snapshot.creation is not None:
                terrain_choices.extend(TerrainChoice("PLACE", site.target, (site.x,site.y,site.z),
                    site.material or "oak_planks", obstruction)
                    for site in row.snapshot.creation.offered_sites
                    if (site.level,site.epoch)==scope and site.y==cell[1]-1
                    and abs(site.x-cell[0])+abs(site.z-cell[2])==1
                    and placement_product(site.target) is not None)
        shelter = row.shelter_geometry if (bound and nearby and frame.body_change is None
            and not self._hold and not self._stopping_effects()
            and row.shelter_geometry is not None and (scope is None or row.shelter_geometry.scope == scope)
            and row.shelter_geometry.anchor == cell) else None
        shelter_review = None
        if obstruction is None and shelter is not None and shelter.incomplete:
            shelter_review = ShelterReview(shelter.scope, shelter.anchor, 0, shelter)
        if shelter_review is not None and row.snapshot.hand_ready:
            # Existing positive physical references; no guessed placement coordinates.
            # Wall/roof/entrance are competing options; L2 chooses a desired edit or null.
            terrain_choices.extend(TerrainChoice("DIG", ref, loc, kind, shelter_review)
                for ref, loc, kind in terrain_digs if loc[1] >= cell[1])
            if "PLACE" in self.operations and row.snapshot.creation is not None:
                terrain_choices.extend(TerrainChoice("PLACE", site.target, (site.x,site.y,site.z),
                    site.material or "oak_planks", shelter_review)
                    for site in row.snapshot.creation.offered_sites
                    if (site.level,site.epoch)==shelter.scope and site.y >= cell[1])
        return replace(
            frame, percepts=frame.percepts + tuple(extra), native_probe=row.request_id,
            route_obstruction=obstruction,
            # Keep physical DIG and PLACE opportunities in both review modes;
            # the model's smaller one-step alias window is a separate concern.
            terrain_choices=diverse_shelter_choices(terrain_choices, MAX_TERRAIN_CHOICES),
            shelter_geometry=shelter, shelter_review=shelter_review,
            # A normally visible block can serve both ordinary work and terrain
            # editing. Only extra side-wall survey facts require the local
            # construction/obstruction purpose, not a material-name filter.
            terrain_dig_refs=tuple(ref for ref, loc, kind in terrain_digs
                if not any(block.key[:3] == loc and block.block == kind
                           for block in row.snapshot.observed_objects.blocks)),
            terrain_readback=terrain_readback,
            tracked_arrival=observed_arrival, tracked_collection=observed_collection, frontier_arrival=frontier_observation,
            gather_offers=tuple(offers), gather_proofs=gather_observed_targets(row),
            gather_kinds=tuple(gather_kinds), dig_grants=tuple((ref, signature) for ref, signature in dig_signatures(row)
                             if ("DIG", ref) in offers),
            dig_denials=dig_denials(row) if "DIG" in self.operations and not self._hold and not self._stopping_effects() else (),
            production_rules=production_rules,
            production_catalog=self._production_catalog if bound and frame.body_change != "DIED" else None,
            carried_stock=observed_carried_stock(row.snapshot) if bound and self._production_catalog is not None and frame.body_change != "DIED" else None,
            current_home=row.current_home if bound and "SLEEP" in self.operations else None,
            attack_offers=tuple((kind, f"{entity}:{since}")
                                for entity, (kind, _, since) in sorted(self.channel.attack_mobs.items()))
            if "ATTACK" in self.operations and not self._hold and not self._stopping_effects() else (),
            food_drop_offers=food_offers,
            equipment=equipment_view(row) if self.operations & EQUIPMENT_OPERATIONS else None,
            agro=qualified_view(row.snapshot) if self.operations & AGRO_OPERATIONS else None,
            nearby_subjects=subjects[0], nearby_subjects_complete=subjects[1],
            nearby_subjects_range=subjects[2],
            subject_origin=subject_origin, subject_scope=subject_scope,
            observed_entity_kinds=_observed_entity_kinds(row.snapshot, location),
            observed_player_presence=_observed_player_presence(row.snapshot, location),
            environment_features=row.snapshot.environment_features if bound else None,
            environment_cells=row.snapshot.environment_cells if bound else (),
            adjacent_direction=direction,
            # A private direction read without the matching observed pose
            # cannot become a Self evidence marker. Body rejects it unissued.
            reflex_input=row.snapshot.reflex_input if (
                subject_origin is not None and subject_scope is not None and frame.body_change is None
            ) else None,
            walk=walk,
            move_intent_directions=move_intents,
            # Inventory and independently observed inactive use are separate
            # Native facts. Core receives current defensive availability, not
            # an assumed equipped-shield grant. Unknown stays unknown.
            defense_available=(
                False if row.snapshot.defense_available is False or row.snapshot.defense_active is True
                else True if row.snapshot.defense_available is True and row.snapshot.defense_active is not True
                else None
            ) if bound and "BRACE" in self.operations and frame.body_change != "DIED" else None,
            defense_used=row.snapshot.defense_used if bound and "BRACE" in self.operations
            and frame.body_change is None and row.request_id is not None
            and row.request_id.endswith(":effect_release:brace_item") else None,
            look_focus=row.snapshot.look_focus if bound and "LOOK" in self.operations
            and frame.body_change is None else None,
        )

    async def _recover_retired_body(self):
        """Join the exclusive old owner before archiving an UNKNOWN result.

        Native certifies retirement only on a correlated fresh spawn. The
        host additionally requires its original held operation, joined owner,
        current attachment, and durable ledger readback. No reconnect, replay,
        or new effect is authorized by death or a healthy frame alone.
        """
        fresh = self._retirement
        held = self._held_operation
        if fresh is None or self._busy:
            return
        self._retirement = None
        proof = fresh.snapshot.retired_body
        if (not self._hold or held is None or proof is None or self._stopping_effects()
                or self.channel.session != fresh.session_id or not self.channel.live
                or self.channel.actor != fresh.snapshot.actor or self.channel._waiting is not None):
            return
        ref, native, old = held
        if (native, old) != (fresh.session_id, proof.actor) or self._identity != (ref.self_id, ref.session_id):
            return
        try:
            archived, cancelled = await _fenced_io(
                joined_io, self.journal.retire_body, ref.session_id, native, old,
                proof.death_seq, fresh, expected_ref=ref,
            )
        except (OSError, MoveHold, sqlite3.Error, ValueError) as error:
            trace.emit("world.body_retirement", ref=ref, phase="HOLD", seq=fresh.seq,
                       error_type=type(error).__name__, reason=str(error)[:200])
            return
        if archived is True:
            self._hold = False
            self._held_operation = self._pending_effect_release = self._terminal_operation = None
            trace.emit("world.body_retirement", ref=ref, phase="RETIRED_UNKNOWN",
                       seq=fresh.seq, old_spawn=old.spawn_seq, death=proof.death_seq)
        if cancelled:
            raise asyncio.CancelledError

    async def _recover_retired_effect(self, row):
        """Accept only a newly observed, exact terminal writer certificate.

        Ordinary observations do not retry an effect, nor imply it succeeded.
        The sole reader can archive the one held operation after its former
        coroutine and matching transport reply have been joined. The same
        accepted frame then advertises fresh ordinary availability.
        """
        pending, held = self._pending_effect_release, self._held_operation
        channel = self.channel
        if (not self._hold or self._busy or pending is None or held is None
                or self._stopping_effects() or not channel.live
                or channel.latest is not row or channel.epoch != pending.epoch
                or channel._waiting is not None or channel._unaccepted is not None
                or channel._late_effect is not None
                or held != (pending.ref, pending.before.session_id, pending.before.snapshot.actor)
                or self._identity != (pending.ref.self_id, pending.ref.session_id)
                or (channel.session, channel.actor) != held[1:]
                or not pending.matches(row)):
            return
        try:
            retired, cancelled = await _fenced_io(joined_io, pending.retire, self.journal, row)
        except (OSError, MoveHold, sqlite3.Error, ValueError) as error:
            # Do not retry an uncertain persistence transaction on every
            # subsequent frame carrying the same writer certificate.
            self._pending_effect_release = None
            trace.emit("world.effect_retirement", ref=pending.ref, phase="HOLD",
                       operation=pending.operation, seq=row.seq, error_type=type(error).__name__,
                       reason=str(error)[:200])
            return
        if retired is True:
            self._hold = False
            self._held_operation = self._pending_effect_release = self._terminal_operation = None
            trace.emit("world.effect_retirement", ref=pending.ref, phase="RETIRED_UNKNOWN",
                       operation=pending.operation, seq=row.seq, observation_kind=row.kind)
        if cancelled:
            raise asyncio.CancelledError

    def _remember_effect_release(self, pending):
        self._pending_effect_release = pending

    def _hold_owned(self, scope):
        # A separate reader/transport fault already latched HOLD; its cause
        # is not silently replaced by eligibility for body retirement.
        if not self._hold:
            self._held_operation = scope
        self._hold = True

    def interrupt_rest(self):
        """Self has interpreted a current danger; settle an already-running rest."""
        if self._resting:
            self._interrupt.set()

    def interrupt_move(self, ref):
        """Request the exact active MOVE's cooperative drain, not release proof."""
        owner = self._move_interrupt_owner
        if owner is None or owner[0] != ref or self._hold:
            return False
        _, channel, epoch, actor, requested = owner
        if (self.channel is not channel or not channel.live or channel.epoch != epoch
                or channel.actor != actor or self._identity != (ref.self_id, ref.session_id)):
            return False
        if not requested.is_set():
            requested.set()
            trace.emit("world.move_interrupt_requested", ref=ref,
                       seq=getattr(channel.latest, "seq", None))
        return True

    @property
    def serialized_operations(self):
        # C's ordinary live skills share one physical slot. Do not change
        # the original B-only fixtures' explicit BUSY/reconsideration path.
        if self._observed_steps or self.operations & {"DIG", "ACQUIRE", "SLEEP", "DROP", "LOOK", *CREATE_OPERATIONS, *EQUIPMENT_OPERATIONS, *AGRO_OPERATIONS, *MENU_EFFECTS}:
            return self.operations
        return ()

    @property
    def physical_authority_held(self):
        """A physical admission fence, independent of cognition availability."""
        return self._hold

    def confirmed_available(self, operation, self_id, session_id):
        """Current owner readback only. No release before settlement or across HOLD."""
        return (
            self._connected
            and self._identity == (self_id, session_id)
            and operation in self.operations
            and not self._busy
            and not self._hold
            and self._preflight_wait is None
            and self.channel is not None
            and self.channel.live
            and self.channel.actor is not None
            and self.channel.latest is not None
            and (self.channel.latest.sleep is None or self.channel.latest.sleep.sleeping is not True)
        )

    async def resolve_move_intent(self, target, ref):
        """Read-only qualification of an L1 direction, not authority to start.

        The caller may use only the real current ordinary frontier returned
        here. Normal operate()/WAL/START independently recheck it again.
        """
        if not valid_move_intent_target(target) or not self.supports_frontier_move:
            return Receipt(ref, None, "MOVE_INTENT_STALE")
        if self._hold:
            return Receipt(ref, None, "HOLD")
        if self._stopping_effects():
            return Receipt(ref, None, "STOPPING_BEFORE_START")
        if self._busy or self._preflight_wait is not None or not self._rest_done.is_set():
            return Receipt(ref, None, "BUSY")
        if not self.confirmed_available("MOVE", ref.self_id, ref.session_id):
            return Receipt(ref, None, "MOVE_INTENT_STALE")

        channel = self.channel
        initial = channel.latest
        origin, world_scope = _subject_pose(initial, _nearby_subjects(initial))
        choice = next((row for row in initial.snapshot.walk_intents
                       if row.status == "UNKNOWN" and row.target == target), None)
        if (choice is None or origin is None or world_scope is None or not self._stationary
                or self._active_destination is not None
                or (initial.snapshot.footing is not None and initial.snapshot.footing.issued)
                or not initial.snapshot.nearby_ready or initial.snapshot.health <= 0
                or initial.snapshot.menu is not None and initial.snapshot.menu.window_open
                or not operation_ready("MOVE", initial.snapshot.hand_ready, initial.snapshot.nearby_ready)):
            return Receipt(ref, None, "MOVE_INTENT_STALE")
        result = await self._read_move_qualification(ref, channel, initial,
            suffix="intent", stale_reason="MOVE_INTENT_STALE", diagnostic="MOVE_INTENT_READ_ONLY")
        if isinstance(result, Receipt):
            return result
        fresh, epoch = result
        current = channel.latest
        if (not channel.unforced_since(epoch, initial.seq)
                or _subject_pose(current, _nearby_subjects(current)) != (origin, world_scope)):
            return Receipt(ref, None, "MOVE_INTENT_STALE")
        foot = current.snapshot.footing
        if foot is not None and foot.walk is not None and not foot.issued:
            for direction in foot.walk.frontiers:
                if (direction.control == choice.control
                        and all(abs(a-b) <= 1e-8 for a, b in
                                zip(direction.direction_xz, choice.direction_xz, strict=True))):
                    real = frontier_target(foot.source_seq, direction.control)
                    if self._eligible("MOVE", real, current):
                        trace.emit("world.move_intent_resolved", ref=ref, seq=current.seq,
                                   status="QUALIFIED", control=choice.control)
                        return real
        # The exact direction could now be physically rejected or still
        # unconfirmed. Do not substitute another heading or mint StepOpen.
        current_choice = next((row for row in current.snapshot.walk_intents
                               if row.control == choice.control
                               and row.direction_xz == choice.direction_xz), None)
        reason = ("MOVE_INTENT_" + current_choice.reason if current_choice is not None
                  else "MOVE_INTENT_UNCONFIRMED")
        trace.emit("world.move_intent_resolved", ref=ref, seq=current.seq,
                   status="NOT_DISPATCHED", control=choice.control, reason=reason)
        return Receipt(ref, None, reason)


    async def operate_reflex_retreat(self, direction, ref, still_current):
        """A short DIRECT intention; its one :before read owns qualification.

        No old token is an authority, and no extra reflex read precedes the
        normal MOVE witness. The same current Body and direction must still
        be admissible when the WAL-backed START is dispatched.
        """
        def refuse(reason, result="STALE_TARGET"):
            trace.emit("world.move_denial", ref=ref, phase="REFLEX_BEFORE_READ", reason=reason,
                       seq=getattr(self.channel.latest, "seq", None) if self.channel else None,
                       intended_direction=direction)
            return Receipt(ref, None, result)

        if (not self._observed_steps or not callable(still_current)
                or not isinstance(direction, tuple) or len(direction) != 2
                or not all(type(v) in (int, float) and math.isfinite(v) for v in direction)
                or not math.isclose(math.hypot(*direction), 1., abs_tol=1e-8)):
            return refuse("REFLEX_INTENTION_UNSUPPORTED")
        if self._hold:
            return refuse("REFLEX_AUTHORITY_UNCONFIRMED", "HOLD")
        if self._stopping_effects() or not still_current():
            return refuse("REFLEX_INTENTION_CHANGED")
        if (not self.confirmed_available("MOVE", ref.self_id, ref.session_id)
                or not self._rest_done.is_set() or self._active_destination is not None):
            return refuse("REFLEX_OWNER_UNAVAILABLE")
        channel = self.channel
        initial = channel.latest
        _, scope = _subject_pose(initial, _nearby_subjects(initial))
        if scope is None:
            return refuse("REFLEX_SCOPE_UNCONFIRMED")
        result = await self._read_move_qualification(ref, channel, initial,
            suffix="before", stale_reason="STALE_TARGET", diagnostic="REFLEX_STEP_BEFORE",
            retreat_direction=direction)
        if isinstance(result, Receipt):
            trace.emit("world.move_denial", ref=ref, phase="REFLEX_BEFORE_READ", reason=result.reason,
                       seq=getattr(channel.latest, "seq", None), intended_direction=direction)
            return result
        fresh, epoch = result
        direct = fresh.snapshot.reflex_input
        current = channel.latest
        selected = (direct.dx, direct.dz) if direct is not None else None

        def denied(reason, result="STALE_TARGET"):
            trace.emit("world.move_denial", ref=ref, phase="BEFORE_RESERVATION",
                       reason=reason, seq=fresh.seq, intended_direction=direction,
                       selected_direction=selected, refusal=fresh.snapshot.reflex_input_refusal)
            return Receipt(ref, None, result)

        if (self.channel is not channel or not channel.unforced_since(epoch, fresh.seq)
                or _subject_pose(fresh, _nearby_subjects(fresh))[1] != scope
                or current is None or (channel._last_world_scope is not None and channel._last_world_scope != scope)):
            return denied("REFLEX_SCOPE_CHANGED")
        if not self.confirmed_available("MOVE", ref.self_id, ref.session_id):
            return denied("REFLEX_OWNER_UNAVAILABLE")
        if direct is None:
            refusal = fresh.snapshot.reflex_input_refusal
            reason = "REFLEX_" + refusal if refusal is not None else "REFLEX_INPUT_UNCONFIRMED"
            return denied(reason, reason)
        if (not direct.valid(fresh.seq) or direct.source_seq != fresh.seq
                or math.fsum(a * b for a, b in zip(selected, direction, strict=True)) < -1e-8
                or not still_current(selected)):
            return denied("REFLEX_DIRECTION_CHANGED")
        trace.emit("world.reflex_input_bound", ref=ref, seq=fresh.seq,
                   intended_direction=direction, selected_direction=selected, control=direct.control)
        # The private input witness is not an ordinary StepTarget or route.
        # Reuse the one MOVE owner, reservation, exact START/STOP and release.
        return await self.operate("MOVE", f"step:{direct.source_seq}", ref,
                                  inspection_current=lambda: still_current(selected),
                                  retreat=True, preflight=fresh)

    async def _read_move_qualification(self, ref, channel, initial, *, suffix, stale_reason, diagnostic,
                                       retreat_direction=None):
        """Common one-read boundary, with no movement reservation or authority."""
        epoch, actor = channel.epoch, channel.actor
        key = ref.request_id + ":" + suffix

        def same_attachment():
            return (self.channel is channel and channel.live and channel.epoch == epoch
                    and channel.actor == actor and self._identity == (ref.self_id, ref.session_id))

        def pending_read():
            # A delayed receive remains correlated and cannot rearm admission.
            if same_attachment() and (key in channel._late_probes or channel._unaccepted is not None):
                self._preflight_wait = epoch, max(initial.seq, channel.latest.seq)

        self._busy = True
        try:
            try:
                async with asyncio.timeout(_NEXT_PROBE_SECONDS):
                    fresh = await channel.probe(epoch, key, **(
                        {"retreat_direction": retreat_direction} if retreat_direction is not None else {}))
            except TimeoutError:
                pending_read()
                if self._hold:
                    return Receipt(ref, None, "HOLD")
                if not same_attachment():
                    return Receipt(ref, None, stale_reason)
                dispatch_phase(ref, "MOVE", "PRE_START_READ_TIMEOUT",
                               reason=diagnostic, pending_read=key in channel._late_probes)
                return Receipt(ref, None, "BUSY")
            except asyncio.CancelledError:
                pending_read()
                raise
            except (OSError, MoveHold, MineflayerProcessError):
                if self.channel is channel and channel.epoch != epoch:
                    return Receipt(ref, None, stale_reason)
                self._hold = True
                self._held_operation = None
                return Receipt(ref, None, "HOLD")
            if self._hold:
                return Receipt(ref, None, "HOLD")
            if self._stopping_effects():
                return Receipt(ref, None, "STOPPING_BEFORE_START")
            current = channel.latest
            if (not same_attachment() or fresh.request_id != key or fresh.seq <= initial.seq
                    or current is None or current.seq < fresh.seq):
                return Receipt(ref, None, stale_reason)
            return fresh, epoch
        finally:
            self._busy = False

    async def operate_inspection(self, target, ref, still_current):
        if self._adjacent is None or not callable(still_current):
            return Receipt(ref, None, "STALE_TARGET")
        return await self.operate("MOVE", target, ref, inspection_current=still_current)

    async def operate_retreat(self, target, ref, still_current):
        place = (_walk_place(self.channel.latest, target)
                 if self.channel is not None and self.channel.latest is not None else None)
        descent = place is not None and place.kind == "descent" and place.drop_height is not None
        if (not self._observed_steps
                or not (target.startswith("step:") or valid_frontier_target(target) or descent)
                or not callable(still_current)):
            return Receipt(ref, None, "STALE_TARGET")
        return await self.operate("MOVE", target, ref, inspection_current=still_current, retreat=True)

    async def operate_counterattack(self, target, ref, still_current):
        """One ordinary ATTACK whose Self-owned reflex intent remains current."""
        if not callable(still_current):
            return Receipt(ref, None, "STALE_TARGET")
        return await self.operate("ATTACK", target, ref, reaction_current=still_current)

    async def operate_brace(self, target, ref, still_current):
        """A bounded shield input under the same physical writer and current intent."""
        if target != "self" or not callable(still_current):
            return Receipt(ref, None, "STALE_TARGET")
        return await self.operate("BRACE", target, ref, reaction_current=still_current)

    async def operate_reflex_swim(self, target, ref, still_current):
        """Emergency breathing or a positively observed shore under the existing writer."""
        if target not in ("surface", "shore") or not callable(still_current):
            return Receipt(ref, None, "STALE_TARGET")
        return await self.operate("SWIM", target, ref, reaction_current=still_current)

    def _unissued_refusal(self, operation, target, ref):
        # A current, positively read attack set can prove loss of the exact
        # offered incarnation, not death or a physical effect. Project it
        # through the ordinary observation reader before the Self rebinds.
        row = self.channel.latest
        if (operation == "ATTACK" and self.channel.live and not self._hold
                and row is not None and row.session_id == self.channel.session
                and row.snapshot.actor is not None and row.snapshot.actor == self.channel.actor
                and row.snapshot.hand_ready and row.snapshot.nearby_ready
                and not any(target == f"{entity}:{since}"
                            for entity, (_, _, since) in self.channel.attack_mobs.items())):
            return AttackPreflightRefusal(ref, None, "STALE_TARGET", target,
                                          self.channel.session, row.seq)
        return Receipt(ref, None, "STALE_TARGET")

    async def operate(self, operation, target, ref, *, inspection_current=None, retreat=False,
                      reaction_current=None, preflight=None):
        if preflight is not None and (operation != "MOVE" or not retreat
                or not target.startswith("step:") or not callable(inspection_current)
                or not isinstance(preflight, MineflayerObservation)
                or preflight.kind != "probe" or preflight.request_id != f"{ref.request_id}:before"):
            return Receipt(ref, None, "STALE_TARGET")
        if (reaction_current is not None and (operation not in {"ATTACK", "BRACE", "SWIM"} or not callable(reaction_current))
                or operation == "BRACE" and reaction_current is None):
            return Receipt(ref, None, "STALE_TARGET")

        emergency = operation == "SWIM" and target == "surface" and reaction_current is not None

        def reaction_valid():
            if reaction_current is None or reaction_current():
                return True
            trace.emit("world.reflex_denial", ref=ref, operation=operation, reason="REFLEX_INTENT_CHANGED",
                       seq=getattr(self.channel.latest, "seq", None))
            return False

        direct = preflight.snapshot.reflex_input if preflight is not None else None
        direct_scope = (_subject_pose(preflight, _nearby_subjects(preflight))[1]
                        if direct is not None else None)

        def valid(row):
            if direct is not None:
                return (row is not None and target == f"step:{direct.source_seq}"
                        and self.channel._last_probe is preflight
                        and self.channel.latest is row and row.snapshot.actor == preflight.snapshot.actor
                        and self.channel.live and self.channel.unforced_since(self.channel.epoch, preflight.seq)
                        and direct_scope is not None
                        and self.channel._last_world_scope in (None, direct_scope)
                        and not self._stopping_effects() and inspection_current())
            return self._eligible(operation, target, row, emergency=emergency) and reaction_valid()

        if (
            not self._connected
            or (ref.self_id, ref.session_id) != self._identity
            or not self.channel.live
        ):
            return Receipt(ref, None, "STALE")
        if operation not in self.operations:
            return Receipt(ref, None, "UNSUPPORTED")
        if self._hold:
            return Receipt(ref, None, "HOLD")
        if self._preflight_wait is not None:
            return Receipt(ref, None, "BUSY")
        # A stale reflex does not wait out pacing or interrupt ongoing rest.
        # Ordinary ATTACK has no additional Self-owned admission predicate; a Reflex uses its current intent.
        if not reaction_valid():
            return Receipt(ref, None, "STALE_TARGET")
        previous = self._attack_repeat
        if (
            operation == "ATTACK" and reaction_current is None and previous is not None
            and previous[:2] == (self.channel.epoch, target)
        ):
            # No operation is reserved or sent while waiting. The ordinary
            # current readiness/identity checks run again before any new hit.
            remaining = previous[2] - asyncio.get_running_loop().time()
            if remaining > 0:
                await asyncio.sleep(remaining)
                if self._stopping_effects():
                    return Receipt(ref, None, "STOPPING_BEFORE_START")
                if (not self.channel.live or self.channel.epoch != previous[0]
                        or (ref.self_id, ref.session_id) != self._identity):
                    return Receipt(ref, None, "STALE_TARGET")
                if self._hold:
                    return Receipt(ref, None, "HOLD")
                if self._attack_repeat != previous:
                    return Receipt(ref, None, "BUSY")
        if operation != "REST" and not self._rest_done.is_set():
            if operation == "LOOK":
                return Receipt(ref, None, "BUSY")  # A weak gaze does not wake REST.
            if not valid(self.channel.latest):
                if operation == "MOVE":
                    self._trace_move_denial(ref, target, self.channel.latest, "REST_INTERRUPT_ELIGIBILITY")
                return self._unissued_refusal(operation, target, ref)
            epoch = self.channel.epoch
            self._interrupt.set()
            await self._rest_done.wait()
            if self._hold or not self.channel.live or self.channel.epoch != epoch:
                return Receipt(ref, None, "HOLD")
        if self._busy or self._preflight_wait is not None:
            return Receipt(ref, None, "BUSY")
        if not valid(self.channel.latest):
            if operation == "MOVE":
                self._trace_move_denial(ref, target, self.channel.latest, "ELIGIBILITY")
            return self._unissued_refusal(operation, target, ref)
        self._busy = True
        self._pending_effect_release = None
        if operation == "MOVE":
            self._move_interrupt_owner = (ref, self.channel, self.channel.epoch,
                                          self.channel.actor, asyncio.Event())
        self._terrain_owner = ((ref.request_id, operation, target, self.channel.epoch)
                               if operation in {"DIG", "PLACE"} else None)
        self._terrain_before = None
        preflight_channel = self.channel
        preflight_epoch = preflight_channel.epoch
        preflight_seq = preflight_channel.latest.seq
        scope = ((ref, self.channel.session, self.channel.actor)
                 if self.channel.actor is not None and operation not in ("REST", "ACQUIRE") else None)
        self._terminal_operation = scope
        try:
            if operation == "REST":
                return await self._rest(ref)
            if operation == "MOVE":
                if direct is not None:
                    return await self._move_reflex(ref, preflight, valid)
                if self._observed_steps and valid_destination_target(target):
                    place = _walk_place(self.channel.latest, target)
                    risk_retreat = (retreat and inspection_current is not None and place is not None
                                    and place.kind == "descent" and place.drop_height is not None)
                    if (inspection_current is not None or retreat) and not risk_retreat:
                        trace.emit("world.move_denial", ref=ref, phase="DESTINATION_BINDING",
                                   reason="INSPECTION_OR_RETREAT_MISMATCH",
                                   seq=getattr(self.channel.latest, "seq", None))
                        raise StaleTarget
                    return await self._move_to(place, ref, inspection_current=inspection_current if risk_retreat else None,
                                               retreat=risk_retreat)
                if self.supports_frontier_move and valid_frontier_target(target):
                    if (inspection_current is not None) != retreat:
                        raise StaleTarget
                    route = _frontier_route(self.channel.latest, target)
                    if route is None or route.target != target:
                        raise StaleTarget
                    # Self alone qualifies the selected independent direction
                    # relative to its subject; never borrow primary-lane geometry.
                    if retreat:
                        return await self._move_to(route, ref, inspection_current=inspection_current, retreat=True)
                    return await self._move_to(route, ref)
                return await self._move(target, ref, self._fix, inspection_current,
                                        retreat=retreat, preflight=preflight)
            if operation == "ACQUIRE":
                result = await observe_pickup(
                    self.channel, ref, target, lambda row: self._eligible("ACQUIRE", target, row),
                )
                self._pickup_attempts.append(target)
                return result
            if operation == "SLEEP":
                return await perform_sleep(
                    self.channel, self.journal, ref, target,
                    lambda row: self._eligible(operation, target, row),
                    self._stopping_effects,
                )
            result = await perform_effect(
                self.channel,
                self.journal,
                ref,
                operation,
                target,
                valid,
                stopping=self._stopping_effects, emergency=emergency,
                release_witness=self._remember_effect_release,
            )
            if operation == "ATTACK" and isinstance(result, ObservedReceipt) and (
                result.outcome, result.reason
            ) == ("SUCCESS", "OBSERVED_HIT"):
                self._attack_repeat = (
                    self.channel.epoch, target, asyncio.get_running_loop().time() + _ATTACK_REPEAT_SECONDS,
                )
            return result
        except PreflightReadTimeout as error:
            # No physical callback or reservation was reached. We still need
            # the same live correlated reader and a ready durable ledger; this
            # must never hide an independently latched transport/writer fault.
            latest = preflight_channel.latest
            if latest is not None and (error.key in preflight_channel._late_probes
                                       or preflight_channel._unaccepted is not None):
                # In-flight timeout: require a frame accepted after this
                # refusal, unless it arrives while the ledger is read back.
                preflight_seq = max(preflight_seq, latest.seq)
            try:
                ready = await joined_io(self.journal.ready)
            except (OSError, sqlite3.Error, MoveHold):
                ready = False
            channel = self.channel
            if (ready is not True or self._hold or scope is None or channel is not preflight_channel
                    or not channel.live
                    or channel.epoch != preflight_epoch
                    or (channel.session, channel.actor) != scope[1:]
                    or self._identity != (ref.self_id, ref.session_id)
                    or channel._waiting is not None or channel._late_effect is not None
                    or channel.latest is None or channel.latest.session_id != channel.session
                    or channel.latest.snapshot.actor != channel.actor):
                self._hold_owned(scope)
                dispatch_phase(ref, operation, "HOLD", reason="PRE_START_OWNER_UNCONFIRMED")
                return Receipt(ref, None, "HOLD")
            if channel.latest.seq <= preflight_seq:
                # A normal accepted same-body observation (or the exact late
                # readback) reopens admission; the next issue obtains its own
                # fresh before-probe. Never release by time alone.
                self._preflight_wait = preflight_epoch, preflight_seq
            dispatch_phase(ref, operation, error.stage, reason=str(error),
                           pending_read=error.key in channel._late_probes)
            # BUSY is an unissued result, not a stale target/route. The normal
            # availability-edge watcher can reopen selection on fresh evidence.
            return Receipt(ref, None, "BUSY")
        except StoppedBeforeDispatch:
            trace.emit("world.effect_not_dispatched", ref=ref, operation=operation,
                       target=target, reason="STOPPING_BEFORE_START")
            return Receipt(ref, None, "STOPPING_BEFORE_START")
        except (StaleTarget, StaleBeforeDispatch) as error:
            self._retire_unissued_move(operation)
            dispatch_phase(ref, operation, getattr(error, "stage", "NOT_DISPATCHED"), reason=str(error)[:200])
            if operation == "MOVE" and isinstance(error, NativeNotApplied) and error.route_reason is not None:
                return MoveRouteRefusal(ref, None, error.route_reason, route_key=error.route_key)
            return self._unissued_refusal(operation, target, ref)
        except CancelledBeforeDispatch:
            self._retire_unissued_move(operation)
            dispatch_phase(ref, operation, "NOT_DISPATCHED", reason="CANCELLED")
            # The cancelled reservation has durably been removed; Action
            # can report a known unissued terminal rather than time-out unknown.
            return Receipt(ref, None, "STOPPING_BEFORE_START")
        except asyncio.CancelledError:
            if operation not in ("REST", "ACQUIRE"):
                self._hold_owned(scope)
            raise
        except (OSError, MoveHold, sqlite3.Error, MineflayerProcessError) as error:
            dispatch_phase(ref, operation, "HOLD", error_type=type(error).__name__,
                           reason=str(error)[:200] if isinstance(error, MoveHold) else None)
            if isinstance(error, (MoveHold, TimeoutError)):
                self._hold_owned(scope)
            else:
                self._hold = True
                self._held_operation = None
            return Receipt(ref, None, "HOLD")
        except Exception:
            # A fault around dispatch is not an observed release.
            self._hold = True
            self._held_operation = None
            raise
        finally:
            self._move_interrupt_owner = None
            self._busy = False
            if not self._hold or self._held_operation is None:
                self._pending_effect_release = None
            if not self._hold:
                self._terminal_operation = None
            self._terrain_owner = self._terrain_before = None
            followup, self._next_step = self._next_step, None
            if followup is not None:
                followup.released.set()

    def _retire_unissued_move(self, operation):
        if operation != "MOVE" or self._adjacent is None or not self._adjacent.spent:
            return
        # The first START admission spent this old grant even if it was
        # positively refused. A different real Native source is required.
        first = self._adjacent.first
        source = first.snapshot.footing.source_seq if first is not None else 0
        self._adjacent = _Adjacent(relative=self._adjacent.relative, retired_source=source)
        self._fix = self._probe_fix = None

    @property
    def supports_frontier_move(self):
        return self._observed_steps and "MOVE" in self.operations

    def _stopping_effects(self):
        return self._action_stopping is not None and self._action_stopping()

    def _trace_move_denial(self, ref, target, row, stage):
        # Diagnostic only: classify only facts this boundary actually sees.
        fix = self._fix
        if self._stopping_effects():
            code = "STOPPING"
        elif row is None:
            code = "NO_CURRENT_READ"
        elif row.snapshot.actor is None or row.snapshot.health <= 0:
            code = "BODY_UNAVAILABLE"
        elif not row.snapshot.nearby_ready:
            code = "NEARBY_UNCONFIRMED"
        elif fix is None or not fix.matches(row):
            code = "GRANT_UNAVAILABLE"
        elif self._adjacent is not None and (self._adjacent.closed or self._adjacent.spent):
            code = "GRANT_RETIRED"
        elif fix.arrived:
            code = "ALREADY_ARRIVED"
        elif valid_destination_target(target) and _walk_place(row, target) is None:
            code = "TARGET_NOT_CURRENT"
        elif valid_frontier_target(target) and _frontier_route(row, target) is None:
            code = "FRONTIER_NOT_CURRENT"
        else:
            code = "ELIGIBILITY_UNKNOWN"
        trace.emit("world.move_denial", ref=ref, phase=stage, reason=code,
                   seq=row.seq if row is not None else None)

    def _eligible(self, operation, target, row, *, emergency=False):
        if operation in {"MOVE", "SWIM", "BRACE", "EAT", "ATTACK", "DIG", "ACQUIRE", "SLEEP", "DROP", "LOOK", *CREATE_OPERATIONS, *EQUIPMENT_OPERATIONS, *AGRO_OPERATIONS} and self._stopping_effects():
            return False
        if row is None or row.snapshot.health <= 0 or row.snapshot.actor is None:
            return False
        if operation in MENU_EFFECTS:
            return (not self._stopping_effects() and row.snapshot.nearby_ready
                    and (row.sleep is None or row.sleep.sleeping is not True)
                    and (operation != "OPEN" or row.snapshot.hand_ready)
                    and menu_binding(row, operation, target) is not None)
        if row.snapshot.menu is not None and row.snapshot.menu.window_open:
            return False
        if row.sleep is not None and row.sleep.sleeping is True:
            return False
        if operation == "SWIM":
            view = row.snapshot.water_state
            oxygen = row.snapshot.oxygen_level
            if not self._observed_steps or view is None:
                return False
            if emergency:
                return (target == "surface" and view.in_water is True and view.submerged is True
                        and type(oxygen) in (int, float) and 0 <= oxygen < REFLEX_OXYGEN_LIMIT + 1)
            return (operation_ready(operation, row.snapshot.hand_ready, row.snapshot.nearby_ready)
                    and target in ("surface", "shore") and view.escape == target)
        if not operation_ready(operation, row.snapshot.hand_ready, row.snapshot.nearby_ready):
            return False
        if operation in AGRO_OPERATIONS:
            return agro_binding(row, operation, target) is not None
        if operation == "LOOK":
            return look_binding(row, target) is not None
        if operation == "SLEEP":
            return self._stationary and available_bed(row, target) is not None
        if operation == "BRACE":
            return (target == "self" and row.snapshot.defense_available is True
                    and row.snapshot.defense_active is not True)
        if operation == "MOVE":
            if self._corridor is not None:
                return self._corridor.eligible(row, target, self._fix)
            if self._adjacent is not None:
                dest = _walk_place(row, target)
                is_destination = (
                    self._observed_steps and dest is not None and dest.target == target
                    and (dest.kind == "item" or not _subject_reached(row, dest))
                )
                frontier = _frontier_route(row, target) if self.supports_frontier_move else None
                is_frontier = frontier is not None and frontier.target == target
                return (
                    not self._adjacent.spent and not self._adjacent.closed
                    and self._fix is not None and self._fix.matches(row)
                    and not self._fix.arrived
                    and ((self._fix.destination == target and not _route_only(row))
                         or is_destination or is_frontier)
                )
            return (
                target == "shelter"
                and self._fix is not None
                and self._fix.matches(row)
                and not self._fix.arrived
                and self._fix.return_margin is not None
                and self._fix.return_margin < 5
            )
        if operation == "REST":
            return (
                target == "self"
                and self._stationary
            )
        if operation == "EAT":
            food = food_binding(row, target)
            return food is not None and food[0] > 0 and food[1] < 20
        if operation == "DROP":
            return drop_binding(row, target) is not None
        if operation in EQUIPMENT_OPERATIONS:
            return equipment_binding(row, operation, target) is not None
        if operation in CREATE_OPERATIONS:
            return creation_binding(row, operation, target) is not None
        if operation in {"DIG", "ACQUIRE"}:
            binding = gather_binding(operation, row, target)
            return (
                binding is not None
                and binding[0] == target and target not in self._pickup_attempts
            )
        # For ATTACK, perform_effect checks this after durable preparation.
        # Its native send reaches stdin.write without another suspension.
        return (
            operation == "ATTACK" and row is self.channel.latest
            and any(target == f"{entity}:{since}"
                    for entity, (_, _, since) in self.channel.attack_mobs.items())
        )

    async def _rest(self, ref):
        self._rest_done.clear()
        self._interrupt.clear()
        epoch = self.channel.epoch
        try:
            before = await self.channel.probe(epoch, ref.request_id + ":before")
            if not self._eligible("REST", "self", before):
                raise StaleTarget
            self._rest_health = before.snapshot.health
            self._resting = True
            await self.channel.probe(epoch, ref.request_id + ":rest")
            try:
                await asyncio.wait_for(self._interrupt.wait(), timeout=_REST_PAUSE_SECONDS)
            except TimeoutError:
                pass
            self._resting = False
            after = await self.channel.probe(epoch, ref.request_id + ":after")
            ended = self._interrupt.is_set() or not self._eligible("REST", "self", after)
            ended |= after.snapshot.health < before.snapshot.health
            healed = int(after.snapshot.health) > int(before.snapshot.health)
            reason = (
                "REST_INTERRUPTED"
                if ended
                else ("RESTED_RECOVERED" if healed else "RESTED_NO_RECOVERY")
            )
            return ObservedReceipt(
                ref,
                after.seq,
                reason,
                "REST",
                "self",
                self.channel.session,
                before.seq,
                None,
                None,
                "FAILED" if ended else "SUCCESS",
            )
        except asyncio.CancelledError:
            # Publish the end of REST through the same reader. A delayed :rest
            # response can no longer report Resting=1 after cancellation.
            self._resting = False
            self._interrupt.set()
            if self.channel.live and self.channel.epoch == epoch:
                try:
                    async with asyncio.timeout(0.5):
                        await self.channel.probe(epoch, ref.request_id + ":cancel")
                except (OSError, MoveHold, MineflayerProcessError):
                    self._hold = True
                    self._held_operation = None
                    self.channel.invalidate()
            raise
        finally:
            self._resting = False
            self._rest_done.set()

    async def _move_to(self, destination, ref, *, inspection_current=None, retreat=False):
        if destination is None or self._fix is None:
            trace.emit("world.move_denial", ref=ref, phase="DESTINATION_BINDING",
                       reason="DESTINATION_OR_GRANT_UNAVAILABLE",
                       seq=getattr(self.channel.latest, "seq", None))
            raise StaleTarget
        epoch = self.channel.epoch
        part = replace(ref, request_id=f"{ref.request_id}:part:0")
        self._active_destination = destination
        frontier = isinstance(destination, _FrontierRoute)
        tracking = not frontier and destination.subject is not None
        arrival = next_walk = collection = None
        try:
            proof, status, cause = await self._move(
                self._fix.destination, part, self._fix, inspection_current, destination=destination, retreat=retreat,
            )
            last = proof.after[-1]
            if proof.released_without_pose:
                status, cause = "UNKNOWN", "POSE_UNCONFIRMED"
            elif not self.channel.unforced_since(epoch, proof.before.seq):
                status = "INTERRUPTED"
            settled_cancelled = proof.cancelled_after_settlement
            if not self._stopping_effects():
                # Even a cancelled Run owns this read-only closure of its
                # already stopped Native drive. Without the exact :next the
                # Native drive can withhold all future grants indefinitely.
                fresh = await self._observe_next_step(
                    part, proof.before.snapshot.footing.source_seq, last.seq, destination=destination,
                    released_without_pose=proof.released_without_pose,
                )
                if fresh is None:
                    if self._hold:
                        return Receipt(ref, None, "HOLD")
                    # STOP and the physical pose already settled. A timed-out
                    # read cannot prove arrival, but does not undo that proof.
                    status = "UNKNOWN"
                else:
                    terminal = fresh.snapshot.destination_status
                    if (tracking and destination.kind == "item" and terminal is not None
                            and terminal.target == destination.target and terminal.collection is not None
                            and terminal.collection.subject == destination.subject
                            and self.channel.unforced_since(epoch, proof.before.seq)):
                        collection = terminal.collection
                    if terminal is None and not proof.released_without_pose:
                        raise MoveHold("continuous MOVE has no linked settled readback")
                    if proof.released_without_pose:
                        # This read retires the already released drive; it is
                        # not a substitute for the earlier failed pose proof.
                        self._retire_settled_grant(proof.before.snapshot.footing.source_seq, last.seq)
                        if collection is not None:
                            last = fresh
                    else:
                        # One cause from the first terminal observation (or, if this
                        # supplied none, from the linked settled observation).
                        cause = cause or terminal.cause
                        next_walk = terminal.next_walk
                        if status == "ARRIVED":
                            status = terminal.status
                        elif terminal.status != status and status != "INTERRUPTED":
                            status = "UNKNOWN"  # A later read cannot elevate a non-arrival.
                        if terminal.subject is not None:
                            if not tracking or terminal.subject.subject != destination.subject or not any(
                                e.entity_id == terminal.subject.entity_id and e.name == destination.kind
                                for e in fresh.snapshot.nearby_entities
                            ):
                                status = "UNKNOWN"
                            elif status == "ARRIVED":
                                arrival = terminal.subject
                        last = fresh
            else:
                status = "UNKNOWN" if proof.released_without_pose else "INTERRUPTED"
                if settled_cancelled:
                    self._retire_settled_grant(proof.before.snapshot.footing.source_seq, last.seq)
            if frontier:
                origin, final = proof.before.snapshot.position, last.snapshot.position
                dx, dz = final.x - origin.x, final.z - origin.z
                forward, distance = dx * destination.dx + dz * destination.dz, math.hypot(dx, dz)
                settled = proof.after[-1].snapshot.position
                heading = (destination.dx, destination.dz)
                # Two actual readbacks agree on the stopped pose. The path
                # may turn or climb; only the original directional envelope
                # and the established same-body stop evidence own arrival.
                if status == "ARRIVED" and (
                    destination.origin_xz != (origin.x, origin.z)
                    or not frontier_arrived(frontier_progress(
                        destination.origin_xz, heading, (settled.x, settled.y, settled.z),
                        surface=_surface_water(proof.after[-1].snapshot),
                    ))
                    or not frontier_arrived(frontier_progress(
                        destination.origin_xz, heading, (final.x, final.y, final.z),
                        surface=_surface_water(last.snapshot),
                    ))
                    or final != settled
                    or not self.channel.unforced_since(epoch, proof.before.seq)
                ):
                    status = "UNKNOWN"
            elif tracking:
                if status == "ARRIVED" and (
                    arrival is None or last.snapshot.position.y != arrival.y
                    or not arrival.reached(_observed_cell(last), tracked_identity=destination.tracked_identity or any(
                        e.entity_id == destination.subject.entity_id and e.born_seq is not None
                        for e in last.snapshot.nearby_entities
                    ))
                    or (destination.tracked_identity or any(
                        e.entity_id == destination.subject.entity_id and e.born_seq is not None
                        for e in last.snapshot.nearby_entities
                    )) and not _subject_reached(last, destination)
                    or not self.channel.unforced_since(epoch, proof.before.seq)
                ):
                    status = "UNKNOWN"
            elif status == "ARRIVED" and (
                proof.displacement <= 0 or last.snapshot.position.y != destination.y
                or not destination.reached(_observed_cell(last))
                or not self.channel.unforced_since(epoch, proof.before.seq)
            ):
                status = "UNKNOWN"
            if not tracking and status == "TARGET_LOST":
                status = "UNKNOWN"
            outcome, reason = MOVE_DESTINATION_RESULTS[status]
            trace.emit("world.move_pose_unknown" if proof.released_without_pose else "world.move_settled",
                       ref=part, index=0, obs_seq=last.seq, outcome=outcome, reason=reason,
                       native_session=self.channel.session, target=destination.target,
                       cause=cause, next_walk=next_walk, collection=collection)
            args = (ref, last.seq, reason, destination.target, self.channel.session, outcome, 1)
            if frontier:
                return FrontierMoveReceipt(*args, forward, distance, not proof.released_without_pose,
                                           cause=cause, control_released=proof.released_without_pose)
            if tracking:
                return TrackedMoveReceipt(*args, arrival if status == "ARRIVED" else None, cause=cause, collection=collection)
            return DestinationMoveReceipt(*args, cause=cause)
        finally:
            self._active_destination = None

    async def _move_reflex(self, ref, preflight, valid):
        """Execute a brief input, independent of ordinary walking qualification."""
        channel = self.channel
        owner = self._move_interrupt_owner
        if owner is None or owner[:4] != (ref, channel, channel.epoch, channel.actor):
            raise StaleTarget
        interrupt = owner[-1]
        direct = preflight.snapshot.reflex_input

        def validate(row):
            if interrupt.is_set() or self._stopping_effects():
                raise StoppedBeforeDispatch
            if not valid(channel.latest if row is preflight else row):
                raise StaleBeforeDispatch("reflex input no longer current")
            # Compatibility numeric parameter on the existing wire. This is
            # not remaining route distance and must not imply an arrival.
            return 1.0

        driver = BoundMove(channel, validate, preflight=preflight)
        proof = await issue_move_dev(driver, self.journal, ref,
            runtime_session=self._identity[1], native_session=channel.session,
            control=direct.control, interrupt=interrupt)
        if proof.released_without_pose:
            return Receipt(ref, None, "EFFECT_AUTHORITY_RELEASED")
        final = proof.after[-1]
        return ReflexMoveReceipt(ref, final.seq, "REFLEX_INPUT_RELEASED", channel.session,
                                 proof.before.seq, proof.start.seq, proof.stop.seq, direct)

    async def _move(self, target, ref, initial, inspection_current=None, *, destination=None, retreat=False,
                    preflight=None):
        before = frontier_origin = None
        frontier = isinstance(destination, _FrontierRoute)
        owner = self._move_interrupt_owner
        interrupt = owner[-1] if owner is not None else None

        def interrupted():
            return interrupt is not None and interrupt.is_set()

        def validate(row):
            nonlocal before, frontier_origin
            current_place = None if destination is None or frontier else _walk_place(row, destination.target)
            if current_place is not None and destination.tracked_identity:
                compatible = (current_place.tracked_identity and current_place.target == destination.target
                              and current_place.kind == destination.kind)
            else:
                compatible = current_place == destination
            fix = self._probe_fix if before is None else self._fix
            if interrupted():
                raise StoppedBeforeDispatch
            if self._stopping_effects():
                if before is None:
                    raise StaleTarget
                # BoundMove.pulse invokes validate *before* exchange/send.
                raise StoppedBeforeDispatch
            if (
                row is None
                or fix is None
                or not fix.matches(row)
                or fix.arrived
                or (
                    not self._corridor.eligible(row, target, fix) if self._corridor is not None else
                    self._adjacent is None and (fix.return_margin is None or fix.return_margin >= 5)
                )
                or (self._adjacent is not None and (
                    self._adjacent.closed or self._adjacent.spent or fix.destination != target
                ))
                or fix.destination != initial.destination
                or fix.direction != initial.direction
                or destination is None and _route_only(row)
                or (destination is not None and (
                    (_frontier_route(row, destination.target) != destination if frontier else not compatible)
                    or frontier and frontier_origin is not None and row.snapshot.position != frontier_origin
                    and not (destination.surface and _surface_route(row.snapshot)
                             and _same_surface_pose(frontier_origin, row.snapshot.position))
                ))
                or (self._corridor is None and fix.release_ms < initial.release_ms)
            ):
                reason = ("NO_MATCHING_GRANT" if row is None or fix is None or not fix.matches(row)
                          else "GRANT_CHANGED" if fix.destination != initial.destination or fix.direction != initial.direction
                          else "TARGET_NOT_CURRENT" if destination is not None and not frontier and not compatible
                          else "FRONTIER_CHANGED" if frontier and _frontier_route(row, destination.target) != destination
                          else "PRECONDITION_UNCONFIRMED")
                trace.emit("world.move_denial", ref=ref, phase="BEFORE_PROBE" if before is None else "BEFORE_START",
                           reason=reason, seq=getattr(row, "seq", None))
                if before is None:
                    raise StaleTarget
                raise StaleBeforeDispatch("route changed after reservation")
            # Check after the read-only probe and again at the actual START boundary.
            # The intent may have changed while the owner awaited durable reservation.
            # The primary-lane geometry is only meaningful for a short
            # direct step. A destination already has its own exact current
            # physical direction checked above; Self checks its danger intent
            # with that same direction (including independent frontiers).
            reason = None
            if retreat and destination is None and (row.snapshot.footing is None or not _retreat_clearance(
                row.snapshot, row.snapshot.footing,
            )):
                reason = "RETREAT_DIRECTION_UNCONFIRMED"
            elif inspection_current is not None and not inspection_current():
                reason = "RETREAT_INTENT_CHANGED" if retreat else "INSPECTION_CHANGED"
            if reason is not None:
                trace.emit("world.move_denial", ref=ref, phase="BEFORE_PROBE" if before is None else "BEFORE_START",
                           reason=reason, seq=row.seq)
                if before is None:
                    raise StaleTarget
                raise StaleBeforeDispatch(reason)
            if before is None:
                before = fix
                if frontier:
                    frontier_origin = row.snapshot.position
            elif self._adjacent is not None:
                # After the durable reservation, immediately before this one START.
                self._adjacent.spent = True
            return fix.remaining

        driver = BoundMove(
            self.channel, validate, destination=destination.target if destination is not None else None,
            preflight=preflight,
        )
        drive_status, drive_cause = "INTERRUPTED", None

        async def wait_for_drive():
            nonlocal drive_status, drive_cause
            async with asyncio.timeout(_DRIVE_WATCH_SECONDS):
                for index in range(_DRIVE_WATCH_MAX):
                    if self._stopping_effects() or interrupted():
                        return
                    async with asyncio.timeout(_NEXT_PROBE_SECONDS):
                        row = await self.channel.watch_destination(
                            driver.epoch, f"{ref.request_id}:watch:{index}", destination.target,
                        )
                    status = row.snapshot.destination_status
                    if status is not None:
                        drive_status, drive_cause = status.status, status.cause
                        return
                    if interrupt is None:
                        await asyncio.sleep(_DRIVE_WATCH_INTERVAL)
                    else:
                        try:
                            async with asyncio.timeout(_DRIVE_WATCH_INTERVAL):
                                await interrupt.wait()
                        except TimeoutError:
                            pass
            raise MoveHold("continuous MOVE did not report local release")

        proof = await issue_move_dev(
            driver,
            self.journal,
            ref,
            runtime_session=self._identity[1],
            native_session=self.channel.session,
            control=destination.control if frontier else initial.direction,
            release_ms=200 if self._observed_steps or self._corridor is not None else initial.release_ms,
            wait_for_release=wait_for_drive if destination is not None else None,
            interrupt=interrupt,
        )
        if destination is not None:
            return proof, drive_status, drive_cause
        final, fix = proof.after[-1], self._probe_fix
        if proof.released_without_pose:
            if self._corridor is not None:
                self._corridor.retire()
            step = proof.before.snapshot.footing
            if self._observed_steps and step is not None:
                if not self._stopping_effects():
                    await self._observe_next_step(ref, step.source_seq, final.seq)
                else:
                    self._retire_settled_grant(step.source_seq, final.seq)
            return ObservedReceipt(ref, final.seq, "MOVE_POSE_UNCONFIRMED", "MOVE", target,
                                   self.channel.session, proof.before.seq, proof.start.seq,
                                   proof.stop.seq, "UNKNOWN")
        progress = proof.displacement > 0
        if self._adjacent is not None or self._corridor is not None:
            step = proof.before.snapshot.footing
            a, b = proof.before.snapshot.position, final.snapshot.position
            # Closing the lateral offset alone is not forward motion.
            progress = (b.x - a.x) * step.dx + (b.z - a.z) * step.dz > 0
        if fix is None or not fix.matches(final) or fix.destination != initial.destination:
            verdict, reason = "UNKNOWN", "TARGET_LOST"
        elif fix.arrived:
            verdict, reason = "SUCCESS", "OBSERVED_ARRIVAL"
        elif fix.remaining is None:
            verdict, reason = "UNKNOWN", "TARGET_LOST"
        elif fix.remaining < before.remaining and progress:
            verdict, reason = "SUCCESS", "OBSERVED_PROGRESS"
        else:
            verdict, reason = "FAILED", "NO_OBSERVED_PROGRESS"
        if self._corridor is not None:
            self._corridor.completed(proof, reason == "OBSERVED_ARRIVAL")
        receipt = ObservedReceipt(
            ref,
            final.seq,
            reason,
            "MOVE",
            target,
            self.channel.session,
            proof.before.seq,
            proof.start.seq,
            proof.stop.seq,
            verdict,
        )
        if self._observed_steps and destination is None and not self._stopping_effects():
            # A cancelled caller still closes its stopped grant in Native,
            # not just the host's projection. This read cannot start motion.
            advanced = verdict == "SUCCESS" and (b.x - a.x) * step.dx + (b.z - a.z) * step.dz >= 0.3
            if step.walk is not None or advanced or proof.cancelled_after_settlement:
                await self._observe_next_step(ref, step.source_seq, final.seq)
        elif self._observed_steps and proof.cancelled_after_settlement:
            self._retire_settled_grant(step.source_seq, final.seq)
        return receipt

    async def _observe_next_step(self, ref, source, sequence, *, destination=None, released_without_pose=False):
        followup = _NextStep(
            f"{ref.request_id}:next", self.channel.epoch, source, sequence, asyncio.Event(), destination,
            released_without_pose,
        )
        self._next_step = followup
        try:
            async with asyncio.timeout(_NEXT_PROBE_SECONDS):
                fields = dict(destination=destination.target) if destination is not None else {}
                return await self.channel.probe(followup.epoch, followup.key, settled_step=source, **fields)
        except (TimeoutError, asyncio.CancelledError):
            # A completed STOP and durable pose settlement precede this
            # read-only probe. Its absence must not become a motion HOLD.
            # A different live attachment is still a genuine transport fault.
            if not self.channel.live or self.channel.epoch != followup.epoch:
                self._hold = True
                self._held_operation = None
            else:
                self._retire_settled_grant(source, sequence)
            return None
        except (OSError, MoveHold, MineflayerProcessError):
            self._hold = True
            self._held_operation = None
            return None
        finally:
            if destination is not None and not released_without_pose:
                self._next_step = None

    def _retire_settled_grant(self, source, sequence):
        if self._adjacent is not None:
            # Require a genuinely newer, unissued Native grant: the active
            # or just-settled grant and diagnostic next_walk never reappear.
            self._adjacent = _Adjacent(relative=self._adjacent.relative,
                                       retired_source=max(source, sequence))
        self._fix = self._probe_fix = None

    async def close(self):
        if self._action_stopping is not None:
            self._action_stopping = lambda: True  # A retired attachment never reopens admission.
        owner, channel = self._session, self.channel
        if channel is not None:
            channel.invalidate()
        close_error = None
        try:
            await super().close()
        except ConnectionError as error:
            # A disconnect may race the normal shutdown request. Preserve
            # its failure unless the actual closed owner and durable ledger
            # establish replacement eligibility below.
            if self.journal is None or type(getattr(owner, "disconnect_receipt", None)) is not NativeDisconnectReceipt:
                raise
            close_error = error

        if self.journal is None:
            if self._hold or self._busy:
                self.restart_safe = False
            return
        # Latch before any awaited journal read/write. A cancelled close
        # cannot accidentally expose the read-only adapter's process-only flag.
        process_safe, self.restart_safe = self.restart_safe, False
        receipt = getattr(owner, "shutdown_receipt", None)
        normal = type(receipt) is NativeShutdownReceipt
        if not normal:
            receipt = getattr(owner, "disconnect_receipt", None)
        closed_owner = (channel is not None and type(receipt) in (NativeShutdownReceipt, NativeDisconnectReceipt)
                        and receipt.session_id == channel.session and owner is channel.child
                        and owner.process_returncode == receipt.exit_code
                        and self._identity is not None and self._identity[0] == self.journal.self_id)
        if close_error is not None and closed_owner and not normal:
            process_safe = True  # Replacement-safe is not normal STOP success.
        cancelled = False
        try:
            ready = await joined_io(self.journal.ready)
            if self._hold and not self._busy and closed_owner:
                # A normal shutdown or an observed terminal disconnect plus
                # joined process can retire the old writer. Unlike live/body
                # replacement evidence, no surviving producer can act here.
                # Independent transport faults deliberately revoke live
                # eligibility; the original admitted scope is retained only
                # as a candidate for this final exact journal match.
                held = self._held_operation or self._terminal_operation
                if not ready and held is not None:
                    ref, native, actor = held
                    if (ref.self_id, ref.session_id) == self._identity and native == receipt.session_id:
                        retire = self.journal.retire_native_shutdown if normal else self.journal.retire_native_disconnect
                        archived, cancelled = await _fenced_io(joined_io, retire, ref, native, actor, receipt)
                        if archived is True:
                            ready = True  # Durable archive + ready readback inside the writer.
                            trace.emit("world.native_session_retirement", ref=ref,
                                       phase="RETIRED_UNKNOWN", terminal_seq=receipt.ack_seq if normal else receipt.connection_end_seq,
                                       source="SHUTDOWN" if normal else "DISCONNECT")
                if ready:
                    self._hold = False
                    self._held_operation = self._pending_effect_release = self._terminal_operation = None
            self.restart_safe = process_safe is True and ready is True and not self._hold and not self._busy
        except (OSError, MoveHold, sqlite3.Error, ValueError) as error:
            self.restart_safe = False
            trace.emit("world.native_session_retirement", phase="HOLD",
                       error_type=type(error).__name__, reason=str(error)[:200])
        if cancelled:
            raise asyncio.CancelledError
        if close_error is not None and not self.restart_safe:
            raise close_error
