"""Session-scoped CPU Perception; omitted still-current state is preserved."""

import asyncio
import math
import re
from collections.abc import Callable
from dataclasses import dataclass, field, replace
from itertools import count

from .agro import AgroView
from .channels import ChannelRef
from .chat import SpeakingOpportunity, Speech
from .creation import placement_product
from .display_names import DisplayName, valid_display_names
from .equipment import EquipmentView
from .home_knowledge import CurrentHome
from .look import LookView, valid_look_view
from .menu import menu_operation, menu_proof_subject
from .observations import (
    LIMITS,
    EnvironmentCell,
    EnvironmentFeature,
    ObservedObjects,
    observed_block_name,
    observed_entity_kind,
    operation_ready,
    valid_environment_cells,
    valid_environment_features,
    valid_observed_objects,
    valid_value,
)
from .prerequisites import (
    CarriedStock,
    ProductionCatalog,
    ProductionRule,
    item_name,
    valid_production_rules,
)
from .route_construction import (
    MAX_TERRAIN_CHOICES,
    MAX_TERRAIN_DIGS,
    RouteObstruction,
    ShelterGeometry,
    ShelterReview,
    TerrainChoice,
)
from .state import nonempty, require
from .walk import (
    ApproachArrival,
    ItemCollection,
    MoveIntentDirection,
    ReflexInput,
    ScopedItemCollection,
    WalkView,
    subject_target,
    valid_approaches,
    valid_destination_target,
    valid_fixed_destinations,
    valid_frontier_position,
    valid_frontier_target,
    valid_move_intent_directions,
    valid_walk_view,
)


@dataclass(frozen=True)
class State:
    type: str
    value: int | None
    subject: str = "self"

    @property
    def status(self):
        return "UNKNOWN" if self.value is None else "OBSERVED"


def surface_water(frame):
    """Only a positive, current body sample supports a floating pose."""
    return (frame is not None and State("BodyInWater", 1) in frame.percepts
            and State("BodySubmerged", 0) in frame.percepts)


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
class AttackCue:
    """One witnessed animation occurrence, not an attack or a target verdict."""
    source_entity_id: int
    source_seen_since: int
    signal: str = "SWING"
    # Horizontal forward-cone inference, never an attack-target statement.
    toward_self: bool | None = None

    @property
    def observed_source(self):
        return f"{self.source_entity_id}:{self.source_seen_since}"


@dataclass(frozen=True)
class NearbySubject:
    """One received current-body relative observation, not a Target or risk verdict."""

    entity_id: int
    born_seq: int | None
    kind: str | None
    relative_position: tuple[float, float, float]
    danger_hint: bool | None
    projectile: bool = False  # positively observed WorldBody entity category

    @property
    def distance(self):
        return math.hypot(*self.relative_position)


def _valid_nearby_subjects(frame, body_since):
    rows, complete, radius = (
        frame.nearby_subjects, frame.nearby_subjects_complete, frame.nearby_subjects_range
    )
    if rows is None:
        return (complete is None and radius is None
                and frame.subject_origin is None and frame.subject_scope is None)
    if (
        type(rows) is not tuple or len(rows) > LIMITS["NearbyCount"]
        or type(complete) is not bool
        or type(radius) not in (int, float) or not 0 < radius < 2**53
        or not math.isfinite(radius)
        or not frame.percepts or frame.speech or frame.damage is not None
        or frame.body_change == "DIED"
    ):
        return False
    # The optional exact location accompanies the same scoped nearby sample.
    # A legacy or unscoped sample still carries relative positions, but it
    # cannot establish movement in an absolute coordinate system.
    origin, scope = frame.subject_origin, frame.subject_scope
    if origin is not None or scope is not None:
        axes = ("PositionX", "PositionY", "PositionZ")
        if (type(scope) is not tuple or len(scope) != 2
                or type(scope[0]) is not str
                or re.fullmatch(r"[a-z0-9_.:/-]{1,128}", scope[0]) is None
                or type(scope[1]) is not int or not 0 < scope[1] < 2**53
                or type(origin) is not tuple or len(origin) != 3
                or not all(type(v) in (int, float) and abs(v) < 2**53
                           and math.isfinite(v) and valid_value(axis, math.floor(v))
                           for axis, v in zip(axes, origin, strict=True))):
            return False
        expected = dict(zip(axes, map(math.floor, origin), strict=True))
        if any(type(state) is not State or (state.subject == "self" and state.type in expected
               and state.value != expected[state.type]) for state in frame.percepts):
            return False
        if (frame.observed_objects is not None and (type(frame.observed_objects) is not ObservedObjects
                or frame.observed_objects.scope != scope)
                or frame.look_focus is not None and (type(frame.look_focus) is not LookView
                or frame.look_focus.scope != scope)
                or type(frame.environment_cells) is not tuple
                or any(type(cell) is not EnvironmentCell or cell.key[:2] != scope
                       for cell in frame.environment_cells)):
            return False
    since = frame.sequence if frame.body_change == "RESTORED" else max(1, body_since)
    return all(
        type(row) is NearbySubject
        and type(row.entity_id) is int and 0 <= row.entity_id < 2**53
        and (row.born_seq is None or (
            type(row.born_seq) is int and since <= row.born_seq <= frame.sequence
        ))
        and (row.kind is None or row.kind == "player" or observed_entity_kind(row.kind))
        and type(row.relative_position) is tuple and len(row.relative_position) == 3
        and all(type(x) in (int, float) and abs(x) <= radius and math.isfinite(x)
                for x in row.relative_position)
        and row.distance <= radius + 1e-8
        and (row.danger_hint is None or type(row.danger_hint) is bool)
        and type(row.projectile) is bool
        for row in rows
    ) and len({row.entity_id for row in rows}) == len(rows)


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
    # Positive subject kinds in this body observation, never a visibility/absence claim.
    observed_entity_kinds: tuple[str, ...] = ()
    # None means unreadable; () is a readable sample with no listed feature.
    environment_features: tuple[EnvironmentFeature, ...] | None = None
    environment_cells: tuple[EnvironmentCell, ...] = ()
    observed_objects: ObservedObjects | None = None  # Evidence in this body frame only.
    adjacent_direction: tuple[int, int] | None = None  # Existing verified front step.
    gather_offers: tuple[tuple[str, str], ...] = ()
    gather_proofs: tuple[str, ...] = ()
    dig_grants: tuple[tuple[str, tuple[int, int, float]], ...] = field(default=(), kw_only=True)
    dig_denials: tuple[str, ...] = field(default=(), kw_only=True)
    equipment: EquipmentView | None = None
    # Bounded current native registry fact, not encounter, relationship or speech.
    observed_player_presence: bool | None = None
    agro: AgroView | None = None
    look_focus: LookView | None = None
    walk: WalkView | None = None  # Current short MOVE opportunity, not a floor object.
    tracked_arrival: tuple[str, ApproachArrival] | None = None
    tracked_collection: tuple[str, ItemCollection] | None = field(default=None, kw_only=True)
    item_collection: ScopedItemCollection | None = field(default=None, kw_only=True)
    # Linked settled Native pose; never a candidate, grant, or new direction.
    frontier_arrival: tuple[str, tuple[float, float, float]] | None = None
    # Body-qualified observed targets; no ecological claims or assumed drops.
    attack_offers: tuple[tuple[str, str], ...] = ()
    food_drop_offers: tuple[tuple[str, str], ...] = ()
    # None = not observed; () = a received empty sample. Partial coverage
    # carries positive rows without implying absence of unreceived entities.
    nearby_subjects: tuple[NearbySubject, ...] | None = None
    nearby_subjects_complete: bool | None = None
    nearby_subjects_range: float | None = None
    # Observed kind per independently admissible gathering reference. None is
    # the legacy Body contract; () is a typed empty set, not a missing kind.
    gather_kinds: tuple[tuple[str, str], ...] | None = None
    # World knowledge only: recipes supported by this Body's configured operations.
    production_rules: tuple[ProductionRule, ...] = ()
    production_catalog: ProductionCatalog | None = None
    carried_stock: CarriedStock | None = None
    current_home: CurrentHome | None = None
    route_obstruction: RouteObstruction | None = None
    shelter_geometry: ShelterGeometry | None = None
    shelter_review: ShelterReview | None = None
    terrain_choices: tuple[TerrainChoice, ...] = ()
    terrain_dig_refs: tuple[str, ...] = ()
    # One current, exact linked Native terrain readback; not the flower
    # inspection stream, an inferred disappearance, or a new action grant.
    terrain_readback: EnvironmentCell | None = None
    # Same-snapshot exact Self position and World scope for comparing motion.
    # Both None on historical or unreadable observations. No movement authority.
    subject_origin: tuple[float, float, float] | None = None
    subject_scope: tuple[str, int] | None = None
    # Physically unresolved current directions, never grants or movement promises.
    move_intent_directions: tuple[MoveIntentDirection, ...] = ()
    attack_cue: AttackCue | None = None
    # Generic current Body defensive ability, not a grant or assumed effect.
    defense_available: bool | None = None
    # Independent linked post-operation defense observation only.
    defense_used: bool | None = None
    reflex_input: ReflexInput | None = field(default=None, kw_only=True)
    speaking_opportunity: SpeakingOpportunity | None = None
    display_names: tuple[DisplayName, ...] = ()
    # Optional independent presentation channel. Never renumber Native frames
    # or use a channel sequence as bodily effect evidence.
    interface_route: str | None = field(default=None, kw_only=True)
    interface_generation: str | None = field(default=None, kw_only=True)


@dataclass(frozen=True)
class Observation:
    state: State
    frame: Frame | None


def _valid_gather_ref(value, operation=None):
    if type(value) is not str:
        return False
    prefix = "dig" if operation == "DIG" else "pickup" if operation == "ACQUIRE" else "(?:dig|pickup)"
    return re.fullmatch(rf"{prefix}:[0-9a-f]{{32}}", value) is not None


def _valid_terrain_readback(frame):
    row = frame.terrain_readback
    if row is None:
        return True
    if (type(row) is not EnvironmentCell
            or type(row.level) is not str or re.fullmatch(r"[a-z0-9_.:/-]{1,128}", row.level) is None
            or type(row.epoch) is not int or not 0 < row.epoch < 2**53
            or not all(type(n) is int and valid_value(axis, n)
                       for axis, n in zip(("PositionX", "PositionY", "PositionZ"), row.key[2:], strict=True))
            or (row.kind != "air" and not observed_block_name(row.kind))
            or not frame.percepts or frame.speech or frame.damage is not None or frame.body_change is not None
            or type(frame.native_probe) is not str
            or re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._:-]{0,120}:after:[0-9]+", frame.native_probe) is None):
        return False
    scope, cell = row.key[:2], row.key[2:]
    if frame.observed_objects is not None and (
        frame.observed_objects.scope != scope or any(
            block.key[:3] == cell and block.block != row.kind for block in frame.observed_objects.current_blocks)):
        return False
    if (any(e.key[:2] != scope or e.key[2:] == cell and (
            (e.kind == "air") != (row.kind == "air")) for e in frame.environment_cells)
            or any(item is not None and item.scope != scope for item in
                   (frame.route_obstruction, frame.shelter_geometry, frame.look_focus, frame.agro))):
        return False
    base = f"{row.level}@{row.epoch}:" + ":".join(map(str, cell))
    states = [state for state in frame.percepts if state.type == "PlaceCell" and
              state.subject.split("#", 1)[0] == base]
    if row.kind == "air":
        return (not any(state.value == 1 for state in states)
                and any(_valid_gather_ref(ref, "DIG") for ref in frame.gather_proofs))
    return (not any(state.value == 0 for state in states) and any(
        state.value == 1 and placement_product(state.subject) == row.kind for state in states))


def gather_targets(perception, operation):
    frame = perception.body_frame
    if frame is None or not perception.operation_ready(operation):
        return ()
    return tuple(ref for op, ref in frame.gather_offers if op == operation)


def gather_target(perception, operation):
    return next(iter(gather_targets(perception, operation)), None)


def gather_available(frame, operation, target):
    return frame is not None and (
        (operation, target) in frame.gather_offers or operation == "ACQUIRE"
        and any(ref == target for _, ref in frame.food_drop_offers)
    )


def attack_available(perception, target):
    frame = perception.body_frame
    return (
        frame is not None and perception.operation_ready("ATTACK")
        and any(ref == target for _, ref in frame.attack_offers)
    )


def _valid_attack_ref(target, sequence):
    match = re.fullmatch(r"(0|[1-9][0-9]*):([1-9][0-9]*)", target) if type(target) is str else None
    return (match is not None and len(match[1]) <= 16 and len(match[2]) <= 16
            and int(match[1]) < 2**53 and int(match[2]) <= sequence)


class Perception:
    def __init__(self, self_id, session_id, *, interface_route=None,
                 interface_visibility="PRIVATE", world_visibility="PUBLIC"):
        require(interface_visibility in ("PRIVATE", "PUBLIC") and world_visibility in ("PRIVATE", "PUBLIC"),
                "invalid configured communication visibility")
        self.interface_route = interface_route
        self.interface_visibility = interface_visibility
        self.world_visibility = world_visibility
        self.interface_generation = None
        self.interface_sequence = -1
        self._interface_speech_sequence = -1
        self._interface = {}
        self._interface_receivers = {}
        self._retired_interface_generations = set()
        self._provider_events = {}
        self.accepted_order = 0
        self.self_id = self_id
        self.session_id = session_id
        self.sequence = -1
        self.body_sequence = -1
        self.body_frame: Frame | None = None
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

    def subscribe_interface(self, receiver):
        token = next(self._ids)
        self._interface_receivers[token] = receiver
        return lambda: self._interface_receivers.pop(token, None)

    def get(self, kind, subject="self"):
        cache = self._interface if self.interface_route is not None and kind == "InterfaceReady" else self._cache
        return cache.get((kind, subject), Observation(State(kind, None, subject), None))

    @property
    def interface_ready(self):
        return self.get("InterfaceReady").state.value == 1

    @property
    def cognitive_available(self):
        return self.body_available or self.interface_route is not None and self.interface_ready

    def presentation_current(self, epoch):
        if self.interface_route is not None:
            return self.interface_ready
        return self.body_epoch == epoch and self.body_available and self.confirmed("InterfaceReady")

    def channel_for(self, frame, route):
        """The accepted frame chooses its source lane, never a reply destination."""
        if frame.interface_route is not None:
            return ChannelRef(route, frame.interface_generation, "EXTERNAL", self.interface_visibility)
        return ChannelRef(route, f"{self.session_id}:{self.body_epoch}", "WORLD", self.world_visibility)

    def channel_current(self, binding):
        if binding.session_id != self.session_id:
            return False
        channel = binding.channel
        if channel is None:
            return self.presentation_current(self.body_epoch) if self.interface_route is not None else self.body_available
        if channel.kind == "EXTERNAL":
            return (self.interface_ready and channel.route == self.interface_route
                    and channel.generation == self.interface_generation
                    and channel.visibility == self.interface_visibility)
        return (self.body_available and channel.generation == f"{self.session_id}:{self.body_epoch}"
                and channel.visibility == self.world_visibility)

    def _fresh_provider_events(self, channel, speech):
        # Dedupe only an independently provided opaque event ID, scoped to
        # the logical route/provider (not reused source sequence or text).
        fresh = []
        for row in speech:
            if row.event_id is not None:
                key = (channel.route, row.event_id)
                if key in self._provider_events:
                    continue
                self._provider_events[key] = None
                if len(self._provider_events) > 4096:
                    self._provider_events.pop(next(iter(self._provider_events)))
            fresh.append(row)
        return tuple(fresh)

    def _receive_interface(self, frame):
        # Only the independently configured presentation lane can carry these
        # data. A combined snapshot cannot fabricate a physical fact or grant.
        require(self.interface_route is not None and frame.interface_route == self.interface_route
                and type(frame.interface_generation) is str and bool(re.fullmatch(r"[a-f0-9]{32}", frame.interface_generation)),
                "unbound presentation scope")
        require(type(frame.sequence) is int and frame.sequence >= 0
                and type(frame.observed_at) is int and frame.observed_at >= 0
                and type(frame.percepts) is tuple
                and (frame.percepts in ((), (State("InterfaceReady", 1),), (State("InterfaceReady", 0),)))
                and all(type(row) is State and type(row.value) is int for row in frame.percepts)
                and type(frame.speech) is tuple
                and all(type(row) is Speech and row.route == self.interface_route
                        and row.sequence <= frame.sequence for row in frame.speech)
                and (frame.speaking_opportunity is None or (
                    type(frame.speaking_opportunity) is SpeakingOpportunity
                    and frame.speaking_opportunity.route == self.interface_route
                    and frame.speaking_opportunity.sequence == frame.sequence))
                and sum(bool(row) for row in (frame.percepts, frame.speech, frame.speaking_opportunity)) == 1
                and replace(frame, interface_route=None, interface_generation=None) == Frame(
                    frame.self_id, frame.session_id, frame.sequence, frame.observed_at,
                    frame.percepts, speech=frame.speech, speaking_opportunity=frame.speaking_opportunity),
                "invalid presentation observation")
        if frame.interface_generation != self.interface_generation:
            if (frame.percepts != (State("InterfaceReady", 1),)
                    or self.interface_ready
                    or frame.interface_generation in self._retired_interface_generations):
                return False  # A different generation requires a confirmed retired predecessor.
            if self.interface_generation is not None:
                self._retired_interface_generations.add(self.interface_generation)
            self.interface_generation = frame.interface_generation
            self.interface_sequence = self._interface_speech_sequence = -1
        if (frame.interface_generation in self._retired_interface_generations
                or frame.sequence <= self.interface_sequence):
            return False
        if not self.interface_ready and not frame.percepts:
            return False
        sequence = self._interface_speech_sequence
        fresh = []
        for row in frame.speech:
            if row.sequence > sequence:
                fresh.append(row)
                sequence = row.sequence
        self._interface_speech_sequence = sequence
        self.interface_sequence = frame.sequence
        if frame.percepts:
            state, = frame.percepts
            if state.value == 0:
                self._retired_interface_generations.add(frame.interface_generation)
            old = self.get("InterfaceReady")
            self._interface[(state.type, state.subject)] = observation = Observation(state, frame)
            if old.state != state:
                for types, receiver in tuple(self._subscriptions.values()):
                    if state.type in types:
                        receiver(observation)
        self.accepted_order += 1
        frame = replace(frame, speech=self._fresh_provider_events(
            self.channel_for(frame, self.interface_route), fresh))
        for receiver in tuple(self._interface_receivers.values()):
            receiver(frame)
        return True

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
        if frame.interface_route is not None or frame.interface_generation is not None:
            return self._receive_interface(frame)
        require(type(frame.sequence) is int and frame.sequence >= 0, "invalid sequence")
        if frame.sequence <= self.sequence:
            return False
        require(
            type(frame.observed_at) is int
            and frame.observed_at >= 0
            and isinstance(frame.percepts, tuple)
            and isinstance(frame.speech, tuple)
            and all(isinstance(item, Speech) for item in frame.speech)
            and (frame.speaking_opportunity is None or (
                type(frame.speaking_opportunity) is SpeakingOpportunity
                and frame.speaking_opportunity.sequence == frame.sequence
                and not frame.speech and not frame.percepts and frame.body_change is None
                and frame.damage is None and frame.native_probe is None
            ))
        )
        require(valid_display_names(frame.display_names) and (not frame.display_names or (
            frame.percepts and not frame.speech and frame.damage is None and frame.body_change != "DIED"
            and (self.body_available or frame.body_change == "RESTORED"))),
            "invalid scoped display names")
        require(_valid_nearby_subjects(frame, self.body_since), "invalid scoped nearby subjects")
        require(frame.reflex_input is None or (
            type(frame.reflex_input) is ReflexInput and frame.reflex_input.valid()
            and frame.reflex_input.source_seq == frame.sequence
            and frame.percepts and not frame.speech and frame.damage is None
            and frame.attack_cue is None and frame.body_change is None
            and frame.subject_scope is not None and frame.subject_origin is not None
            and frame.walk is None and frame.adjacent_direction is None
            and not any(row.type == "StepTarget" and row.value is not None for row in frame.percepts)
            and not any(row.type == "StepOpen" and row.value == 1 for row in frame.percepts)
            and type(frame.native_probe) is str
            and re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._:-]{0,120}:before", frame.native_probe)),
            "invalid scoped Reflex input")
        require(all(value is None or type(value) is bool
                    for value in (frame.defense_available, frame.defense_used))
                and (frame.defense_available is None or (
                    frame.percepts and not frame.speech and frame.damage is None
                    and frame.attack_cue is None and frame.body_change != "DIED"))
                and (frame.defense_used is None or (
                    frame.percepts and not frame.speech and frame.damage is None
                    and frame.attack_cue is None and frame.body_change is None
                    and isinstance(frame.native_probe, str)
                    and re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._:-]{0,120}:effect_release:brace_item", frame.native_probe))),
                "invalid current defense observation")
        # Most ordinary physical frames carry no production knowledge.
        if type(frame.production_rules) is not tuple or frame.production_rules:
            require(
                valid_production_rules(frame.production_rules)
                and frame.percepts and not frame.speech
                and frame.damage is None and frame.body_change != "DIED",
                "invalid production knowledge",
            )
        if frame.production_catalog is not None or frame.carried_stock is not None:
            require((frame.production_catalog is None or type(frame.production_catalog) is ProductionCatalog)
                    and (frame.carried_stock is None or type(frame.carried_stock) is CarriedStock)
                    and frame.percepts and not frame.speech and frame.damage is None
                    and frame.body_change != "DIED", "invalid current production catalog/stock")
        require(valid_move_intent_directions(frame.move_intent_directions)
                and (not frame.move_intent_directions or (
                    frame.subject_origin is not None and frame.subject_scope is not None
                    and (frame.walk is None or (frame.walk.frontiers_checked
                        and not ({row.control for row in frame.move_intent_directions}
                                 & {row.control for row in frame.walk.frontiers})))
                    and frame.percepts
                    and not frame.speech and frame.damage is None and frame.body_change is None
                    and State("Stationary", 1) in frame.percepts
                    and State("NearbyReady", 1) in frame.percepts
                )), "invalid MOVE intent directions")
        obstruction = frame.route_obstruction
        require(obstruction is None or (type(obstruction) is RouteObstruction
                and type(obstruction.scope) is tuple and len(obstruction.scope) == 2
                and type(obstruction.scope[0]) is str and type(obstruction.scope[1]) is int
                and type(obstruction.cell) is tuple and len(obstruction.cell) == 3
                and all(type(v) is int for v in obstruction.cell)
                and type(obstruction.sequence) is int and 0 <= obstruction.sequence <= frame.sequence
                and frame.percepts and not frame.speech and frame.body_change is None and frame.damage is None
                and obstruction.reason in {"NO_ROUTE", "ROUTE_UNKNOWN", "FOOT_CLEARANCE", "SUPPORT", "HEAD_CLEARANCE",
                                           "JUMP_ALIGNMENT", "DESCENT_ALIGNMENT"}
                and obstruction.next_walk in {"NO_LANE", "CANDIDATE", "UNKNOWN"}
                and valid_move_intent_directions(obstruction.directions)
                and (not obstruction.directions or (
                    obstruction.directions == frame.move_intent_directions
                    and obstruction.heading is None
                    and ((obstruction.reason, obstruction.next_walk) == ("ROUTE_UNKNOWN", "UNKNOWN")
                         if any(row.status == "UNKNOWN" for row in obstruction.directions)
                         else (obstruction.reason, obstruction.next_walk) == ("NO_ROUTE", "NO_LANE"))
                ))
                and (obstruction.reason != "ROUTE_UNKNOWN" or bool(obstruction.directions))
                and (obstruction.observed_at is None or type(obstruction.observed_at) is int
                     and 0 <= obstruction.observed_at <= frame.observed_at)
                and (obstruction.heading is None or type(obstruction.heading) is tuple
                     and len(obstruction.heading) == 2
                     and all(type(v) is int and -1000 <= v <= 1000 for v in obstruction.heading)
                     and obstruction.heading != (0, 0))
                and (frame.walk is None or obstruction.heading is not None or obstruction.observed_at is not None)), "invalid route obstruction")
        shelter, review = frame.shelter_geometry, frame.shelter_review
        require(shelter is None or (type(shelter) is ShelterGeometry and frame.percepts
                and frame.body_change is None and frame.damage is None
                and (frame.observed_objects is None or frame.observed_objects.scope == shelter.scope)),
                "invalid shelter geometry")
        require(review is None or (type(review) is ShelterReview and shelter is not None
                and review.geometry == shelter and review.scope == shelter.scope
                and review.cell == shelter.anchor and review.sequence == 0
                and shelter.incomplete and obstruction is None), "invalid shelter review")
        refs = frame.terrain_dig_refs
        require(type(refs) is tuple and len(refs) <= MAX_TERRAIN_DIGS and len(set(refs)) == len(refs)
                and all(("DIG", ref) in frame.gather_offers for ref in refs), "invalid terrain DIG refs")
        choices = frame.terrain_choices
        require(type(choices) is tuple and len(choices) <= MAX_TERRAIN_CHOICES and
                all(type(c) is TerrainChoice and (obstruction is not None or review is not None) and c.obstruction == (obstruction or review)
                    and c.operation in ("DIG", "PLACE") and observed_entity_kind(c.block)
                    and type(c.cell) is tuple and len(c.cell) == 3 and all(type(v) is int for v in c.cell)
                    and type(c.target) is str and (
                        (c.operation, c.target) in frame.gather_offers if c.operation == "DIG"
                        else State("PlaceCell", 0, c.target) in frame.percepts)
                    for c in choices) and len(set(choices)) == len(choices), "invalid terrain choices")
        home = frame.current_home
        require(home is None or (
            type(home) is CurrentHome and frame.percepts and not frame.speech
            and frame.damage is None and frame.body_change != "DIED"
            and (frame.observed_objects is None or frame.observed_objects.scope == home.scope)
            and all(cell.key[:2] == home.scope for cell in frame.environment_cells)
        ), "invalid current home")
        kinds = frame.observed_entity_kinds
        require(
            type(kinds) is tuple and len(kinds) <= LIMITS["NearbyCount"]
            and all(observed_entity_kind(kind) for kind in kinds)
            and len(set(kinds)) == len(kinds)
            and (not kinds or (frame.percepts and not frame.speech
                               and frame.damage is None and frame.body_change != "DIED")),
            "invalid positive entity observations",
        )
        require(
            valid_environment_features(frame.environment_features)
            and valid_environment_cells(frame.environment_cells)
            and ((frame.environment_features is None and not frame.environment_cells) or (
                frame.percepts and not frame.speech and frame.damage is None
                and frame.body_change != "DIED"
            )),
            "invalid environment observations",
        )
        objects = frame.observed_objects
        require(
            valid_observed_objects(objects, frame.sequence)
            and (objects is None or (
                frame.percepts and not frame.speech and frame.damage is None
                and frame.body_change != "DIED"
                and all(cell.key[:2] == objects.scope for cell in frame.environment_cells)
            )),
            "invalid object observations",
        )
        focus = frame.look_focus
        require(
            valid_look_view(focus, frame.sequence)
            and (focus is None or (
                frame.percepts and not frame.speech and frame.damage is None
                and frame.body_change is None
                and all(row.born_seq >= max(1, self.body_since) for row in focus.entities)
                and (focus.witness is None or frame.native_probe == f"{focus.witness[:-7]}:after:0")
            )),
            "invalid scoped LOOK observation",
        )
        offers, proofs = frame.gather_offers, frame.gather_proofs
        require(
            type(offers) is tuple and len(offers) <= LIMITS["NearbyCount"] + MAX_TERRAIN_DIGS + 3
            and all(
                type(row) is tuple and len(row) == 2
                and row[0] in ("DIG", "ACQUIRE") and _valid_gather_ref(row[1], row[0])
                for row in offers
            )
            and len(set(offers)) == len(offers)
            and sum(op == "ACQUIRE" for op, _ in offers) <= LIMITS["NearbyCount"]
            and sum(op == "DIG" and target not in refs for op, target in offers) <= 3
            and (frame.gather_kinds is None or (
                type(frame.gather_kinds) is tuple
                and len(frame.gather_kinds) == len(offers)
                and all(type(row) is tuple and len(row) == 2 and _valid_gather_ref(row[0])
                        and observed_entity_kind(row[1]) for row in frame.gather_kinds)
                and len({row[0] for row in frame.gather_kinds}) == len(offers)
                and {row[0] for row in frame.gather_kinds} == {row[1] for row in offers}
            ))
            and type(frame.dig_grants) is tuple
            and len(frame.dig_grants) <= MAX_TERRAIN_DIGS + 3
            and all(type(row) is tuple and len(row) == 2 and _valid_gather_ref(row[0], "DIG")
                    and ("DIG", row[0]) in offers
                    and type(row[1]) is tuple and len(row[1]) == 3
                    and type(row[1][0]) is int and 0 <= row[1][0] < 2**53
                    and type(row[1][1]) is int and -1 <= row[1][1] < 2**53
                    and type(row[1][2]) in (int, float) and 0 <= row[1][2] <= 6000
                    for row in frame.dig_grants)
            and len(dict(frame.dig_grants)) == len(frame.dig_grants)
            and type(frame.dig_denials) is tuple and len(frame.dig_denials) <= MAX_TERRAIN_DIGS + 3
            and all(_valid_gather_ref(ref, "DIG") and ("DIG", ref) not in offers for ref in frame.dig_denials)
            and len(set(frame.dig_denials)) == len(frame.dig_denials)
            and type(proofs) is tuple and len(proofs) <= LIMITS["NearbyCount"] + 1
            and all(_valid_gather_ref(item) for item in proofs)
            and len(set(proofs)) == len(proofs)
            and (not (offers or proofs) or (
                frame.percepts and not frame.speech and frame.damage is None
                and frame.body_change != "DIED" and (not proofs or frame.native_probe is not None)
            )),
            "invalid scoped gather observation",
        )
        require(_valid_terrain_readback(frame), "invalid correlated terrain readback")
        attacks, foods = frame.attack_offers, frame.food_drop_offers
        require(
            type(attacks) is tuple and len(attacks) <= LIMITS["NearbyCount"]
            and all(type(row) is tuple and len(row) == 2
                    and observed_entity_kind(row[0]) and row[0] != "item"
                    and _valid_attack_ref(row[1], frame.sequence)
                    and max(1, self.body_since) <= int(row[1].split(":")[1])
                    for row in attacks)
            and len({row[1] for row in attacks}) == len(attacks)
            and type(foods) is tuple and len(foods) <= LIMITS["NearbyCount"]
            and all(type(row) is tuple and len(row) == 2 and observed_entity_kind(row[0])
                    and _valid_gather_ref(row[1], "ACQUIRE") and objects is not None
                    and any(drop.item == row[0] for drop in objects.drops)
                    for row in foods)
            and len({row[1] for row in foods}) == len(foods)
            and (not (attacks or foods) or (
                frame.percepts and not frame.speech and frame.damage is None
                and frame.body_change != "DIED"
            )),
            "invalid scoped mob or food observations",
        )
        require(
            frame.equipment is None or (
                type(frame.equipment) is EquipmentView and frame.percepts
                and not frame.speech and frame.damage is None and frame.body_change != "DIED"
            ),
            "invalid player equipment observation",
        )
        require(
            frame.agro is None or (
                type(frame.agro) is AgroView and frame.percepts and not frame.speech
                and frame.damage is None and frame.body_change != "DIED"
                and (frame.agro.readback is None or frame.native_probe is not None)
            ),
            "invalid scoped agriculture observation",
        )
        presence = frame.observed_player_presence
        require(
            presence is None or (
                type(presence) is bool and frame.percepts and not frame.speech
                and frame.damage is None and frame.body_change != "DIED"
            ),
            "invalid scoped player presence observation",
        )
        if frame.walk is not None:
            step = next((row.value for row in frame.percepts if row.type == "StepTarget"
                         and row.subject == "self"), None)
            require(
                valid_walk_view(frame.walk) and not frame.speech and frame.damage is None
                and frame.body_change is None
                and type(step) is int and max(1, self.body_since) <= step <= frame.sequence
                and (frame.walk.destination is None or (
                    max(1, self.body_since) <= frame.walk.destination.seq <= step
                ))
                and valid_approaches(frame.walk.approaches, frame.sequence)
                and valid_fixed_destinations(frame.walk.fixed_destinations, step)
                and all(dest.seq >= max(1, self.body_since) for dest in frame.walk.fixed_destinations)
                and all(dest.seq >= max(1, self.body_since) and dest.subject.born_seq >= max(1, self.body_since)
                        for dest in frame.walk.approaches)
                and State("StepOpen", 1) in frame.percepts
                and State("AtStep", 0) in frame.percepts
                and State("NearbyReady", 1) in frame.percepts
                and (not frame.walk.route_only or frame.adjacent_direction is None),
                "invalid scoped MOVE observation",
            )
        if frame.tracked_arrival is not None:
            proof = frame.tracked_arrival
            require(
                type(proof) is tuple and len(proof) == 2
                and valid_destination_target(proof[0])
                and type(proof[1]) is ApproachArrival and proof[1].valid(frame.sequence)
                and (subject_target(proof[0]) is None or subject_target(proof[0]) == proof[1].subject)
                and not frame.speech and frame.damage is None and frame.body_change is None
                and frame.native_probe is not None and frame.native_probe.endswith(":next"),
                "invalid tracked MOVE arrival",
            )
        if frame.tracked_collection is not None:
            proof = frame.tracked_collection
            require(
                type(proof) is tuple and len(proof) == 2
                and type(proof[1]) is ItemCollection and proof[1].valid(frame.sequence)
                and subject_target(proof[0]) == proof[1].subject
                and proof[1].born_seq >= max(1, self.body_since)
                and not frame.speech and frame.damage is None and frame.body_change is None
                and frame.native_probe is not None and frame.native_probe.endswith(":next")
                and frame.frontier_arrival is None and frame.walk is None,
                "invalid tracked item collection",
            )
        if frame.frontier_arrival is not None:
            proof = frame.frontier_arrival
            require(
                type(proof) is tuple and len(proof) == 2 and valid_frontier_target(proof[0])
                and max(1, self.body_since) <= int(proof[0].split(":")[1]) < frame.sequence
                and valid_frontier_position(proof[1], surface=surface_water(frame))
                and all(State(f"Position{axis}", math.floor(value)) in frame.percepts
                        for axis, value in zip("XYZ", proof[1], strict=True))
                and not frame.speech and frame.damage is None and frame.body_change is None
                and frame.native_probe is not None and frame.native_probe.endswith(":next")
                and frame.walk is None and frame.tracked_arrival is None
                and frame.adjacent_direction is None and State("StepOpen", 1) not in frame.percepts,
                "invalid frontier MOVE arrival",
            )
        direction = frame.adjacent_direction
        if direction is not None:
            require(
                type(direction) is tuple and len(direction) == 2
                and all(type(n) is int for n in direction) and sum(map(abs, direction)) == 1
                and not frame.speech and frame.damage is None and frame.body_change != "DIED"
                and State("StepOpen", 1) in frame.percepts,
                "invalid observed step direction",
            )
        if not self.body_available and frame.body_change is None:
            return False  # No life, target or message can leak across the resync gap.
        if frame.item_collection is not None:
            fact = frame.item_collection
            body = self.body_frame
            scope = (body.observed_objects.scope if body is not None and body.observed_objects is not None
                     else body.look_focus.scope if body is not None and body.look_focus is not None else None)
            require(
                type(fact) is ScopedItemCollection and fact.valid(frame.sequence)
                and max(1, self.body_since) <= fact.body_spawn <= self.body_sequence
                and (self.body_since < 1 or fact.body_spawn == self.body_since)
                and scope == (fact.level, fact.epoch)
                and replace(frame, item_collection=None) == Frame(
                    frame.self_id, frame.session_id, frame.sequence, frame.observed_at, ()),
                "invalid passive item collection",
            )
        cue = frame.attack_cue
        if cue is not None:
            require(
                type(cue) is AttackCue and type(cue.source_entity_id) is int
                and 0 <= cue.source_entity_id < 2**53 and type(cue.source_seen_since) is int
                and max(1, self.body_since) <= cue.source_seen_since <= self.body_sequence
                and cue.signal in ("SWING", "INCOMING_MOTION", "INCOMING_OBJECT")
                and (cue.signal == "SWING" or cue.toward_self is True)
                and (cue.toward_self is None or type(cue.toward_self) is bool)
                and replace(frame, attack_cue=None) == Frame(
                    frame.self_id, frame.session_id, frame.sequence, frame.observed_at, ())
                and self.body_frame is not None and self.body_frame.nearby_subjects is not None
                and any((row.entity_id, row.born_seq) == (cue.source_entity_id, cue.source_seen_since)
                        and (cue.signal != "INCOMING_OBJECT" or row.projectile)
                        and (cue.signal == "SWING" or self.body_frame.subject_scope is not None)
                        for row in self.body_frame.nearby_subjects),
                "invalid attack cue occurrence",
            )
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
        menu = tuple(row for row in frame.percepts if isinstance(row, State)
                     and row.type in ("MenuOffer", "MenuProof", "MenuStock", "MenuOwned", "MenuState"))
        open_menu_offers = {row.subject for row in menu if row.type == "MenuOffer"
                            and menu_operation(row.subject) == "OPEN"}
        require(len(menu) <= 192 and all(
            (item_name(row.subject) and type(row.value) is int and 0 <= row.value <= 36 * 64
             and (row.subject not in {"extended","generic_menu","furnace_menu"} or row.value == 1)
             if row.type == "MenuStock" else (type(row.value) is int and 0 <= row.value <= 2**31-1
                                              and row.subject in open_menu_offers) if row.type == "MenuState"
             else row.value == 1 and (
                 menu_operation(row.subject) is not None if row.type == "MenuOffer"
                 else row.subject == "self" if row.type == "MenuOwned"
                 else menu_proof_subject(row.subject, frame.native_probe)))
            for row in menu
        ) and sum(row.type == "MenuProof" for row in menu) <= 1
            and sum(row.type == "MenuState" for row in menu) <= 8
            and (not menu or frame.body_change is None and not frame.speech and frame.damage is None),
            "invalid current menu observation")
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
            self.body_frame = frame
        self._speech_sequence = speech_sequence
        if frame.percepts or frame.body_change:
            self._cache = {key: item for key, item in self._cache.items()
                           if key[0] not in ("MenuOffer", "MenuProof", "MenuStock", "MenuOwned")}
        self._cache.update(updates)
        if frame.speech:
            frame = replace(frame, speech=tuple(row for row in frame.speech if row.route is None
                or self._fresh_provider_events(self.channel_for(frame, row.route), (row,))))
        self.accepted_order += 1
        for receiver in tuple(self._frame_receivers.values()):
            receiver(frame)
        self._updated.set()
        self._updated.clear()
        for observation in changes:
            for types, receiver in tuple(self._subscriptions.values()):
                if observation.state.type in types:
                    receiver(observation)
        return True
