from __future__ import annotations

import json
import math
import re
import unicodedata
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Union

from relay_self.provenance import Provenance
from relay_v02.agro import AGRO_EFFECTS, AgroProof, AgroView, HandTransfer
from relay_v02.display_names import DisplayName, valid_display_names
from relay_v02.equipment import EQUIPMENT_WIRE_EFFECTS, EquipmentView
from relay_v02.home_knowledge import CurrentHome
from relay_v02.look import (
    LOOK_ENTITY_LIMIT,
    LOOK_TERRAIN_LIMIT,
    LookEntity,
    LookSurface,
    LookTerrain,
    LookView,
    valid_look_view,
)
from relay_v02.observations import (
    MAX_ENVIRONMENT_FEATURES,
    EnvironmentCell,
    EnvironmentFeature,
    ObservedBlock,
    ObservedDrop,
    ObservedGaze,
    ObservedObjects,
    observed_entity_kind,
    valid_environment_cells,
    valid_environment_features,
    valid_observed_objects,
)
from relay_v02.release import DROP_EFFECT
from relay_v02.route_construction import ShelterGeometry
from relay_v02.walk import (
    MOVE_NEXT_WALK,
    MOVE_STOP_CAUSES,
    ApproachArrival,
    ApproachSubject,
    FrontierDirection,
    ItemCollection,
    MoveIntentDirection,
    ReflexInput,
    ScopedItemCollection,
    WalkDestination,
    WalkView,
    destination_anchor,
    subject_target,
    valid_approaches,
    valid_destination_target,
    valid_fixed_destinations,
    valid_frontier_target,
    valid_frontiers,
    valid_move_intent_directions,
    valid_walk_destination,
    valid_walk_view,
)

from .v02_agro import qualified_view
from .v02_creation import CREATION_EFFECT, CREATION_MODES, CreateReadback, CreationView, PlaceCell
from .v02_gather import GATHER_MODES, Collection, GatherObservation
from .v02_look import LOOK_EFFECT
from .v02_menu import MENU_EFFECTS, MenuView, decode_menu
from .v02_release import DropReadback, DropView

MINEFLAYER_VERSION = "4.39.0"
MINEFLAYER_PROVENANCE_SOURCE = "mineflayer"
MINEFLAYER_NEARBY_ENTITY_SOURCE_SCOPE = "mineflayer_entity_registry"
MINEFLAYER_NEARBY_ENTITY_MAX_DISTANCE = 16.0
MINEFLAYER_NEARBY_ENTITY_MAX_ENTITIES = 16
PAPER_HOME_RETURN_VIEW = "paper_home_return_v1"
HOME_CORRIDOR = "home_corridor"
OBSERVED_STEPS = "observed_steps"
_MOVE_MODES = ("adjacent_once", OBSERVED_STEPS, HOME_CORRIDOR)
_CORRIDOR_LEGS = ("enter", "leave", "return")
_WALK_CONTROLS = ("forward", "left", "right", "back")
_MOVE_DESTINATION_STATUSES = ("ARRIVED", "BLOCKED", "UNKNOWN", "INTERRUPTED", "NO_PROGRESS", "LIMIT", "TARGET_LOST")
_LIFE_VIEWS = ("v1", "paper_home_v1", PAPER_HOME_RETURN_VIEW)

_OBSERVATION_KINDS = frozenset(
    {
        "spawn",
        "health",
        "time",
        "inventory",
        "entities",
        "entity_renewed",
        "move",
        "forcedMove",
        "shelter",
        "surroundings",
        "crop",
        "sleep",
        "probe",
        "death",
        "respawn",
    }
)
PASSIVE_EFFECT_RELEASE_KINDS = _OBSERVATION_KINDS - {"probe", "spawn", "death", "respawn"}
_EFFECTS = frozenset(
    {
        "set_control",
        "clear_controls",
        "equip_item",
        "consume_held",
        "look",
        "attack_entity",
        *CREATION_EFFECT.values(),
        *MENU_EFFECTS.values(),
        *AGRO_EFFECTS.values(),
        *EQUIPMENT_WIRE_EFFECTS,
        "dig_block", DROP_EFFECT,
        LOOK_EFFECT,
        "swim_escape", "brace_item",
        "sleep_at_bed",
        "wake_self",
    }
)
_EFFECT_RESULTS = frozenset({"applied", "rejected"})
_CONTROLS = frozenset(
    {"forward", "back", "left", "right", "jump", "sprint", "sneak"}
)


class MineflayerAdapterProtocolError(ValueError):
    """Raised when the target-local Mineflayer JSONL protocol is malformed."""


@dataclass(frozen=True, slots=True)
class MineflayerLaunchConfig:
    host: str = "127.0.0.1"
    port: int = 25565
    username: str = "RelaySelf"
    version: str | None = None
    chat: str = "off"
    move: str = "off"
    life_view: str = "off"
    creation: str = "off"
    gather: str = "off"
    sleep: bool = False
    release: bool = False
    equipment: bool = False
    look: bool = False
    agro: bool = False
    menu: bool = False
    menu_extended: bool = False
    auth: str = "offline"

    def __post_init__(self) -> None:
        _require_text("host", self.host)
        _require_port(self.port)
        _require_text("username", self.username)
        if self.version is not None:
            _require_text("version", self.version)
        if self.auth not in ("offline", "microsoft") or self.auth == "microsoft" and (
            self.host != "127.0.0.1" or self.port < 1024 or self.port == 25565
            or self.version != "1.21.8" or not re.fullmatch(r"[A-Za-z0-9_]{3,16}", self.username)
            or self.life_view == PAPER_HOME_RETURN_VIEW
        ):
            raise MineflayerAdapterProtocolError("invalid isolated Microsoft authentication mode")
        if self.chat != "off" and (
            self.chat not in ("receive", "reply_public")
            or self.host != "127.0.0.1"
            or self.port == 25565
            or self.version != "1.21.8"
        ):
            raise MineflayerAdapterProtocolError("chat requires an isolated supported DEV world")

        if self.gather != "off" and (
            self.gather not in GATHER_MODES or self.host != "127.0.0.1"
            or self.port == 25565 or self.version != "1.21.8"
            or self.life_view == PAPER_HOME_RETURN_VIEW
        ):
            raise MineflayerAdapterProtocolError("gather requires an isolated supported DEV world")
        if self.move != "off" and (
            self.move not in _MOVE_MODES
            or self.host != "127.0.0.1"
            or self.port == 25565
            or self.version != "1.21.8"
        ):
            raise MineflayerAdapterProtocolError("adjacent_once requires isolated DEV")

        if self.life_view != "off" and (
            self.life_view not in _LIFE_VIEWS or self.host != "127.0.0.1"
            or self.port == 25565 or self.version != "1.21.8"
        ):
            raise MineflayerAdapterProtocolError("life view requires isolated DEV")
        if (
            type(self.creation) is not str or self.creation not in CREATION_MODES
            or self.creation != "off" and (
                self.host != "127.0.0.1" or self.port == 25565 or self.version != "1.21.8"
                or self.life_view == PAPER_HOME_RETURN_VIEW
            )
        ):
            raise MineflayerAdapterProtocolError("creation requires a dedicated DEV world")
        if type(self.release) is not bool or self.release and (
            self.host != "127.0.0.1" or self.port == 25565 or self.version != "1.21.8"
            or self.life_view == PAPER_HOME_RETURN_VIEW
        ):
            raise MineflayerAdapterProtocolError("DROP requires a dedicated DEV world")
        if type(self.sleep) is not bool or self.sleep and self.life_view not in ("v1", "paper_home_v1"):
            raise MineflayerAdapterProtocolError("sleep requires the isolated life view")
        if type(self.equipment) is not bool or self.equipment and (
            self.host != "127.0.0.1" or self.port == 25565 or self.version != "1.21.8"
            or self.life_view == PAPER_HOME_RETURN_VIEW
        ):
            raise MineflayerAdapterProtocolError("equipment requires an isolated DEV world")
        if type(self.look) is not bool or self.look and (
            self.host != "127.0.0.1" or self.port == 25565 or self.version != "1.21.8"
            or self.life_view == PAPER_HOME_RETURN_VIEW
        ):
            raise MineflayerAdapterProtocolError("LOOK requires a dedicated DEV world")
        if type(self.agro) is not bool or self.agro and (
            self.host != "127.0.0.1" or self.port == 25565 or self.version != "1.21.8"
            or self.life_view == PAPER_HOME_RETURN_VIEW
        ):
            raise MineflayerAdapterProtocolError("agriculture requires an isolated DEV world")
        if type(self.menu_extended) is not bool or self.menu_extended and not self.menu:
            raise MineflayerAdapterProtocolError("invalid extended menu scope")
        if type(self.menu) is not bool or self.menu and (self.host != "127.0.0.1" or self.port == 25565 or self.version != "1.21.8" or self.life_view == PAPER_HOME_RETURN_VIEW):
            raise MineflayerAdapterProtocolError("menu requires isolated Paper")
        if self.move == HOME_CORRIDOR and self.life_view != PAPER_HOME_RETURN_VIEW:
            raise MineflayerAdapterProtocolError("home corridor requires current Paper readback")
        if self.life_view == PAPER_HOME_RETURN_VIEW and (
            self.move not in ("off", HOME_CORRIDOR) or self.chat != "off"
        ):
            raise MineflayerAdapterProtocolError("return view cannot use separate MOVE or chat")

    def argv(
        self,
        bridge_path: str | Path,
        *,
        node_executable: str = "node",
    ) -> tuple[str, ...]:
        _require_text("node_executable", node_executable)
        path = str(bridge_path)
        _require_text("bridge_path", path)
        values = [
            node_executable,
            path,
            "--host",
            self.host,
            "--port",
            str(self.port),
            "--username",
            self.username,
        ]
        if self.version is not None:
            values.extend(["--version", self.version])
        if self.auth == "microsoft":
            values.extend(["--auth", "microsoft"])
        if self.chat != "off":
            values.extend(["--chat", self.chat])
        if self.move != "off":
            values.extend(["--move", self.move])
        if self.life_view != "off":
            values.extend(["--life-view", self.life_view])
        if self.creation != "off":
            values.extend(["--creation", self.creation])
        if self.gather != "off":
            values.extend(["--gather", self.gather])
        if self.sleep:
            values.extend(["--sleep", "observed"])
        if self.release:
            values.extend(["--release", "on"])
        if self.equipment:
            values.extend(["--equipment", "armor"])
        if self.look:
            values.extend(["--look", "observed"])
        if self.agro:
            values.extend(["--agro", "on"])
        if self.menu:
            values.extend(["--menu", "extended" if self.menu_extended else "observed"])
        return tuple(values)


@dataclass(frozen=True, slots=True)
class MineflayerPosition:
    x: float
    y: float
    z: float

    def __post_init__(self) -> None:
        _require_number("position.x", self.x)
        _require_number("position.y", self.y)
        _require_number("position.z", self.z)


def mineflayer_yaw_to_target(
    current: MineflayerPosition,
    target: MineflayerPosition,
) -> float:
    """Map a target position into Mineflayer's target-native yaw convention."""

    if not isinstance(current, MineflayerPosition):
        raise MineflayerAdapterProtocolError(
            "current position must be MineflayerPosition"
        )
    if not isinstance(target, MineflayerPosition):
        raise MineflayerAdapterProtocolError(
            "target position must be MineflayerPosition"
        )
    dx = target.x - current.x
    dz = target.z - current.z
    if dx == 0 and dz == 0:
        raise MineflayerAdapterProtocolError(
            "cannot compute Mineflayer yaw for the current horizontal position"
        )
    return math.atan2(-dx, -dz)


@dataclass(frozen=True, slots=True)
class MineflayerTime:
    time_of_day: int
    day: int
    is_day: bool

    def __post_init__(self) -> None:
        _require_non_negative_int("time_of_day", self.time_of_day)
        _require_non_negative_int("day", self.day)
        _require_bool("is_day", self.is_day)


@dataclass(frozen=True, slots=True)
class MineflayerInventoryItem:
    name: str
    count: int
    slot: int

    def __post_init__(self) -> None:
        _require_text("inventory item name", self.name)
        _require_non_negative_int("inventory item count", self.count)
        _require_non_negative_int("inventory item slot", self.slot)


@dataclass(frozen=True, slots=True)
class MineflayerEntityFact:
    entity_id: int
    name: str | None
    entity_type: str | None
    distance: float
    position: MineflayerPosition
    protected: bool = False
    born_seq: int | None = None  # absent only on legacy snapshots; zero means no server birth

    def __post_init__(self) -> None:
        if self.born_seq is not None:
            _require_non_negative_int("entity born_seq", self.born_seq)
            if self.born_seq >= 2**53:
                raise MineflayerAdapterProtocolError("entity birth outside sequence range")
        if type(self.protected) is not bool:
            raise MineflayerAdapterProtocolError("invalid protected entity fact")
        _require_non_negative_int("entity id", self.entity_id)
        if self.name is not None:
            _require_text("entity name", self.name)
        if self.entity_type is not None:
            _require_text("entity type", self.entity_type)
        _require_non_negative_number("entity distance", self.distance)
        if not isinstance(self.position, MineflayerPosition):
            raise MineflayerAdapterProtocolError(
                "entity position must be MineflayerPosition"
            )


@dataclass(frozen=True, slots=True)
class MineflayerNearbyEntitiesCoverage:
    source_scope: str
    max_distance: float
    max_entities: int
    candidate_count: int
    truncated: bool

    def __post_init__(self) -> None:
        _require_text("nearby entity source_scope", self.source_scope)
        if self.source_scope != MINEFLAYER_NEARBY_ENTITY_SOURCE_SCOPE:
            raise MineflayerAdapterProtocolError(
                "nearby entity source_scope must identify Mineflayer's entity registry"
            )
        _require_non_negative_number("nearby entity max_distance", self.max_distance)
        _require_non_negative_int("nearby entity max_entities", self.max_entities)
        if self.max_distance != MINEFLAYER_NEARBY_ENTITY_MAX_DISTANCE:
            raise MineflayerAdapterProtocolError(
                "nearby entity max_distance changed from the adapter contract"
            )
        if self.max_entities != MINEFLAYER_NEARBY_ENTITY_MAX_ENTITIES:
            raise MineflayerAdapterProtocolError(
                "nearby entity max_entities changed from the adapter contract"
            )
        _require_non_negative_int(
            "nearby entity candidate_count",
            self.candidate_count,
        )
        _require_bool("nearby entity truncated", self.truncated)


@dataclass(frozen=True, slots=True)
class MineflayerActor:
    entity_id: int
    spawn_seq: int

    def __post_init__(self) -> None:
        _require_non_negative_int("controlled actor ID", self.entity_id)
        _require_non_negative_int("controlled actor spawn", self.spawn_seq)
        if self.spawn_seq == 0:
            raise MineflayerAdapterProtocolError("controlled actor requires a spawn")


@dataclass(frozen=True, slots=True)
class MineflayerControlRelease:
    """Native-observed control release, not a spatial arrival or WAL settlement."""
    action_id: str
    actor: MineflayerActor

    def __post_init__(self):
        _require_probe_request_id(self.action_id)
        if (not self.action_id.endswith(":stop") or type(self.actor) is not MineflayerActor
                or not 0 <= self.actor.entity_id < 2**53
                or not 0 < self.actor.spawn_seq < 2**53):
            raise MineflayerAdapterProtocolError("invalid MOVE control release")


@dataclass(frozen=True, slots=True)
class MineflayerEffectRelease:
    """A correlated terminal writer observation, not an effect outcome."""
    action_id: str
    actor: MineflayerActor

    def __post_init__(self):
        _require_probe_request_id(self.action_id)
        base, sep, effect = self.action_id.rpartition(":")
        if (not base or not sep or effect not in {
            *CREATION_EFFECT.values(), *EQUIPMENT_WIRE_EFFECTS, *AGRO_EFFECTS.values(),
            DROP_EFFECT, "attack_entity", "swim_escape", "dig_block", "brace_item",
            "look_at_observed", "equip_item", "consume_held",
        } or type(self.actor) is not MineflayerActor):
            raise MineflayerAdapterProtocolError("invalid effect release")


@dataclass(frozen=True, slots=True)
class MineflayerRetiredBody:
    """Old incarnation and its observed death, never authority of a new body."""
    entity_id: int
    spawn_seq: int
    death_seq: int

    @property
    def actor(self):
        return MineflayerActor(self.entity_id, self.spawn_seq)

    def __post_init__(self):
        if (not all(type(n) is int for n in (self.entity_id,self.spawn_seq,self.death_seq))
                or not 0 <= self.entity_id < 2**53
                or not 0 < self.spawn_seq < self.death_seq < 2**53):
            raise MineflayerAdapterProtocolError("invalid retired body")


@dataclass(frozen=True, slots=True)
class MineflayerWalkObservation:
    source: str
    kind: str

    def __post_init__(self):
        if self.source not in ("nearby", "look") or not (
            observed_entity_kind(self.kind) or self.kind == "player"
        ):
            raise MineflayerAdapterProtocolError("invalid walking observation")


@dataclass(frozen=True, slots=True)
class MineflayerWalk:
    control: str
    observed: MineflayerWalkObservation | None
    destination: WalkDestination | None = None
    # Adaptive-only opening may start with a jump or a turn, not a direct stride.
    route_only: bool = False
    approaches: tuple[WalkDestination, ...] = field(default=(), compare=False)
    frontiers: tuple[FrontierDirection, ...] = field(default=(), compare=False)
    frontiers_checked: bool = field(default=False, compare=False)
    fixed_destinations: tuple[WalkDestination, ...] = field(default=(), compare=False)

    def __post_init__(self):
        if (
            self.control not in _WALK_CONTROLS
            or type(self.route_only) is not bool
            or self.observed is not None and type(self.observed) is not MineflayerWalkObservation
            or not valid_approaches(self.approaches) or not valid_frontiers(self.frontiers)
            or not valid_fixed_destinations(self.fixed_destinations)
            or type(self.frontiers_checked) is not bool
            or self.destination is not None and not (
                valid_walk_destination(self.destination) and not self.destination.tracked_identity
                and self.observed == MineflayerWalkObservation(self.destination.source, self.destination.kind)
            )
        ):
            raise MineflayerAdapterProtocolError("invalid walking binding")


@dataclass(frozen=True, slots=True)
class MineflayerDestinationStatus:
    target: str
    status: str
    subject: ApproachArrival | None = None
    cause: str | None = None
    next_walk: str | None = None
    collection: ItemCollection | None = None

    def __post_init__(self):
        if not (valid_destination_target(self.target) or valid_frontier_target(self.target)) or (
            self.status not in _MOVE_DESTINATION_STATUSES
            or self.cause is not None and (
                type(self.cause) is not str or self.cause not in MOVE_STOP_CAUSES
                or self.status == "ARRIVED"
            )
            or self.next_walk is not None and (
                type(self.next_walk) is not str or self.next_walk not in MOVE_NEXT_WALK
            )
            or self.collection is not None and (
                type(self.collection) is not ItemCollection or not self.collection.valid(2**53 - 1)
                or subject_target(self.target) != self.collection.subject
            )
            or self.status == "TARGET_LOST" and not valid_destination_target(self.target)
            or self.subject is not None and (
                type(self.subject) is not ApproachArrival or not self.subject.valid(2**53 - 1)
                or self.status != "ARRIVED" or not valid_destination_target(self.target)
            )
        ):
            raise MineflayerAdapterProtocolError("invalid MOVE destination status")


@dataclass(frozen=True, slots=True)
class MineflayerFooting:
    """One measured direction; an optional destination is a scoped cue, never a route grant."""

    source_seq: int
    dx: int | float
    dz: int | float
    issued: bool
    leg: str | None = None
    walk: MineflayerWalk | None = None

    @property
    def control(self):
        if self.walk is not None:
            return self.walk.control
        return "back" if self.leg == "leave" else "forward"

    def __post_init__(self):
        if self.walk is None:
            direction_ok = (
                type(self.dx) is int and type(self.dz) is int and abs(self.dx) + abs(self.dz) == 1
            )
        else:
            direction_ok = (
                type(self.walk) is MineflayerWalk and self.leg is None
                and type(self.dx) in (int, float) and type(self.dz) in (int, float)
                and abs(self.dx) <= 1 + 1e-8 and abs(self.dz) <= 1 + 1e-8
                and abs(math.hypot(self.dx, self.dz) - 1) <= 1e-8
            )
        if (
            type(self.source_seq) is not int or not 0 < self.source_seq < 2**53
            or not direction_ok or type(self.issued) is not bool
            or (self.leg is not None and self.leg not in _CORRIDOR_LEGS)
            or (self.walk is not None and (self.walk.frontiers or self.walk.frontiers_checked) and (
                self.issued or not valid_walk_view(WalkView(
                    self.walk.control, origin_xz=(0, 0), direction_xz=(self.dx, self.dz),
                    frontiers=self.walk.frontiers,
                ))
            ))
        ):
            raise MineflayerAdapterProtocolError("invalid adjacent footing")


@dataclass(frozen=True, slots=True)
class MineflayerWaterState:
    submerged: bool | None
    in_water: bool | None
    grounded: bool | None
    escape: str | None
    escape_status: str | None = None
    return_status: str | None = None
    return_distance: int | None = None

    def __post_init__(self):
        if (any(v is not None and type(v) is not bool for v in (self.submerged,self.in_water,self.grounded))
                or self.escape not in (None,"surface","shore")
                or self.escape_status not in (None,"CLEAR","UNKNOWN","STANCE","UNQUALIFIED","OBSTRUCTED","BOUNDED","INAPPLICABLE")
                or self.escape_status is not None and ((self.escape is not None) != (self.escape_status == "CLEAR"))
                or self.return_status not in (None,"NONE","QUALIFIED","BLOCKED","UNKNOWN")
                or self.return_distance is not None and (
                    type(self.return_distance) is not int or not 0 <= self.return_distance <= 128
                    or self.return_status in (None,"NONE"))
                or self.return_status == "QUALIFIED" and (self.submerged is not True or self.in_water is not True
                                                         or self.return_distance is None)
                or self.escape == "surface" and (self.submerged is not True or self.in_water is not True)
                or self.escape == "shore" and (self.submerged is not False or self.in_water is not True)):
            raise MineflayerAdapterProtocolError("invalid aquatic MOVE observation")


@dataclass(frozen=True, slots=True)
class MineflayerSnapshot:
    health: float
    food: float
    food_saturation: float
    oxygen_level: float | None
    position: MineflayerPosition
    time: MineflayerTime | None
    inventory: tuple[MineflayerInventoryItem, ...]
    nearby_entities: tuple[MineflayerEntityFact, ...]
    nearby_entities_coverage: MineflayerNearbyEntitiesCoverage
    # Missing on historical streams. No operation may infer a grant from omission.
    hand_ready: bool = False
    nearby_ready: bool = False
    actor: MineflayerActor | None = None
    footing: MineflayerFooting | None = None
    environment_features: tuple[EnvironmentFeature, ...] | None = None
    environment_cells: tuple[EnvironmentCell, ...] = ()
    observed_objects: ObservedObjects | None = None
    creation: CreationView | None = None
    gather: GatherObservation | None = None
    release: DropView | None = None
    equipment: EquipmentView | None = None
    agro: AgroView | None = None
    look_focus: LookView | None = None
    destination_status: MineflayerDestinationStatus | None = None
    menu: MenuView | None = None
    control_release: MineflayerControlRelease | None = None
    effect_release: MineflayerEffectRelease | None = None
    retired_body: MineflayerRetiredBody | None = None
    water_state: MineflayerWaterState | None = None
    # Optional ordinary observed-step qualification, never a MOVE grant.
    walk_qualification: str | None = None
    walk_intents: tuple[MoveIntentDirection, ...] = ()
    defense_supported: bool = False
    defense_available: bool | None = None
    defense_active: bool | None = None
    defense_used: bool | None = None
    reflex_input: ReflexInput | None = None
    reflex_input_refusal: str | None = None
    display_names: tuple[DisplayName, ...] = ()

    def __post_init__(self) -> None:
        if ((self.reflex_input is not None or self.reflex_input_refusal is not None) and (
                self.footing is not None or self.walk_intents or self.actor is None
                or self.reflex_input is not None and (type(self.reflex_input) is not ReflexInput
                    or self.reflex_input_refusal is not None)
                or self.reflex_input_refusal is not None and (type(self.reflex_input_refusal) is not str
                    or self.reflex_input_refusal not in {
                        "BODY_UNAVAILABLE", "KNOWN_HAZARD", "OBSTRUCTED", "FALL_RISK", "MIXED_BLOCKED"}))):
            raise MineflayerAdapterProtocolError("invalid reflex input observation")
        if (type(self.defense_supported) is not bool
                or any(v is not None and type(v) is not bool for v in (
                    self.defense_available, self.defense_active, self.defense_used))
                or self.defense_used is True and self.defense_active is not False):
            raise MineflayerAdapterProtocolError("invalid shield observation")
        if self.walk_qualification is not None and (
            type(self.walk_qualification) is not str or self.walk_qualification not in {
                "NO_LANE", "STANCE_UNCONFIRMED", "QUIET_UNCONFIRMED", "ROUTE_UNKNOWN",
                "CANDIDATE", "REQUALIFIED", "RETIRED", "OWNED_MOVE_INVALID",
                "OWNED_MOVE", "NOT_ORDINARY", "CHECK_UNKNOWN", "CLOSED",
            } or self.walk_qualification == "NO_LANE" and self.footing is not None
        ):
            raise MineflayerAdapterProtocolError("invalid walk qualification")
        if (not valid_move_intent_directions(self.walk_intents)
                or self.walk_intents and (
                    self.actor is None or not self.nearby_ready or self.health <= 0
                    or (self.footing is None and (
                        self.walk_qualification not in {"NO_LANE", "ROUTE_UNKNOWN"}
                        or self.walk_qualification == "NO_LANE"
                        and any(row.status == "UNKNOWN" for row in self.walk_intents)))
                    or (self.footing is not None and (
                        self.footing.issued or self.footing.walk is None
                        or self.walk_qualification not in {"CANDIDATE", "REQUALIFIED"}
                        or not self.footing.walk.frontiers_checked
                        or {row.control for row in self.walk_intents}
                           & {row.control for row in self.footing.walk.frontiers}))
                )):
            raise MineflayerAdapterProtocolError("invalid MOVE intent directions")
        if self.water_state is not None and type(self.water_state) is not MineflayerWaterState:
            raise MineflayerAdapterProtocolError("invalid aquatic view")
        if self.control_release is not None and (
            type(self.control_release) is not MineflayerControlRelease
            or self.actor != self.control_release.actor or self.retired_body is not None
        ):
            raise MineflayerAdapterProtocolError("unmatched MOVE control release")
        if self.effect_release is not None and (
            type(self.effect_release) is not MineflayerEffectRelease
            or self.actor != self.effect_release.actor or self.retired_body is not None
            or self.control_release is not None
        ):
            raise MineflayerAdapterProtocolError("unmatched effect release")
        if self.retired_body is not None and (
            type(self.retired_body) is not MineflayerRetiredBody
            or type(self.actor) is not MineflayerActor
            or self.actor.entity_id != self.retired_body.entity_id
            or not self.retired_body.death_seq < self.actor.spawn_seq < 2**53
        ):
            raise MineflayerAdapterProtocolError("unmatched retired body")
        if self.menu is not None and type(self.menu) is not MenuView:
            raise MineflayerAdapterProtocolError("invalid menu observation")
        if self.destination_status is not None and (
            type(self.destination_status) is not MineflayerDestinationStatus or self.footing is not None
        ):
            raise MineflayerAdapterProtocolError("terminal MOVE status cannot confer a step")
        if not valid_look_view(self.look_focus):
            raise MineflayerAdapterProtocolError("invalid current LOOK view")
        if self.release is not None and type(self.release) is not DropView:
            raise MineflayerAdapterProtocolError("invalid current DROP view")
        if self.creation is not None and type(self.creation) is not CreationView:
            raise MineflayerAdapterProtocolError("invalid current creation view")
        if self.equipment is not None and type(self.equipment) is not EquipmentView:
            raise MineflayerAdapterProtocolError("invalid current equipment view")
        if self.agro is not None and type(self.agro) is not AgroView:
            raise MineflayerAdapterProtocolError("invalid current agriculture view")
        if not valid_environment_cells(self.environment_cells):
            raise MineflayerAdapterProtocolError("invalid environment cell observation")
        if not valid_environment_features(self.environment_features):
            raise MineflayerAdapterProtocolError("invalid environment features")
        if not valid_observed_objects(self.observed_objects):
            raise MineflayerAdapterProtocolError("invalid object observations")
        if self.footing is not None and not isinstance(self.footing, MineflayerFooting):
            raise MineflayerAdapterProtocolError("untyped adjacent footing")
        if self.actor is not None and not isinstance(self.actor, MineflayerActor):
            raise MineflayerAdapterProtocolError("invalid controlled actor")
        _require_bool("hand readiness", self.hand_ready)
        _require_bool("nearby readiness", self.nearby_ready)
        _require_non_negative_number("health", self.health)
        _require_non_negative_number("food", self.food)
        _require_non_negative_number("food_saturation", self.food_saturation)
        if self.oxygen_level is not None:
            _require_non_negative_number("oxygen_level", self.oxygen_level)
        if not isinstance(self.position, MineflayerPosition):
            raise MineflayerAdapterProtocolError(
                "snapshot position must be MineflayerPosition"
            )
        if self.observed_objects is not None and self.observed_objects.adjacent_walls:
            p = self.position
            for block in self.observed_objects.adjacent_walls:
                if (
                    block.block in {"air", "cave_air", "void_air", "water", "lava", "unknown"}
                    or abs(block.x - math.floor(p.x)) + abs(block.z - math.floor(p.z)) != 1
                    or block.y not in (math.floor(p.y), math.floor(p.y) + 1)
                    or math.dist((p.x, p.y + 1.6, p.z),
                                 (block.x + 0.5, block.y + 0.5, block.z + 0.5)) > 4
                ):
                    raise MineflayerAdapterProtocolError("invalid adjacent wall observation")
        if self.look_focus is not None and self.look_focus.origin != (
            self.position.x, self.position.y, self.position.z
        ):
            raise MineflayerAdapterProtocolError("LOOK origin does not match snapshot")
        if self.time is not None and not isinstance(self.time, MineflayerTime):
            raise MineflayerAdapterProtocolError(
                "snapshot time must be MineflayerTime or None"
            )
        if not isinstance(self.inventory, tuple) or not all(
            isinstance(item, MineflayerInventoryItem) for item in self.inventory
        ):
            raise MineflayerAdapterProtocolError(
                "snapshot inventory must be MineflayerInventoryItem tuple"
            )
        if not isinstance(self.nearby_entities, tuple) or not all(
            isinstance(entity, MineflayerEntityFact)
            for entity in self.nearby_entities
        ):
            raise MineflayerAdapterProtocolError(
                "snapshot nearby_entities must be MineflayerEntityFact tuple"
            )
        if not isinstance(
            self.nearby_entities_coverage,
            MineflayerNearbyEntitiesCoverage,
        ):
            raise MineflayerAdapterProtocolError(
                "snapshot nearby_entities_coverage must be "
                "MineflayerNearbyEntitiesCoverage"
            )
        if self.display_names:
            objects = self.observed_objects
            allowed = set()
            if self.hand_ready:
                allowed.update(("item", item.name) for item in self.inventory if item.count > 0)
            if self.nearby_ready:
                allowed.update(("entity", row.name) for row in self.nearby_entities
                               if row.entity_type != "player" and row.name not in ("player", "item"))
                if objects is not None:
                    allowed.update(("item", row.item) for row in objects.drops if row.item)
            if objects is not None:
                allowed.update(("block", row.block) for row in objects.current_blocks)
            focus = self.look_focus
            if focus is not None and focus.witness is not None:
                allowed.update(("entity", row.kind) for row in focus.entities
                               if row.kind not in ("player", "item"))
                allowed.update(("block", row.block) for row in focus.terrain
                               if row.block not in ("air", "cave_air", "void_air"))
                if focus.front_surface is not None:
                    allowed.add(("block", focus.front_surface.block))
            if (not valid_display_names(self.display_names) or self.actor is None or self.health <= 0
                    or any((row.kind, row.subject) not in allowed for row in self.display_names)):
                raise MineflayerAdapterProtocolError("unobserved public display name")
        elif not valid_display_names(self.display_names):
            raise MineflayerAdapterProtocolError("invalid public display names")
        coverage = self.nearby_entities_coverage
        observed_count = len(self.nearby_entities)
        if observed_count > coverage.max_entities:
            raise MineflayerAdapterProtocolError(
                "snapshot nearby_entities exceeds declared max_entities"
            )
        if coverage.candidate_count < observed_count:
            raise MineflayerAdapterProtocolError(
                "nearby entity candidate_count cannot be smaller than observed count"
            )
        if coverage.truncated:
            if (
                coverage.candidate_count <= coverage.max_entities
                or observed_count != coverage.max_entities
            ):
                raise MineflayerAdapterProtocolError(
                    "truncated nearby entity coverage is inconsistent with counts"
                )
        elif coverage.candidate_count != observed_count:
            raise MineflayerAdapterProtocolError(
                "non-truncated nearby entity coverage must include every candidate"
            )


@dataclass(frozen=True, slots=True)
class MineflayerMessage:
    session_id: str
    seq: int

    def __post_init__(self) -> None:
        _require_text("session_id", self.session_id)
        _require_seq(self.seq)

    @property
    def provenance(self) -> Provenance:
        return Provenance(
            source=MINEFLAYER_PROVENANCE_SOURCE,
            reference=f"{self.session_id}:{self.seq}",
        )


@dataclass(frozen=True, slots=True)
class MineflayerAdapterStarted(MineflayerMessage):
    mineflayer_version: str
    config: MineflayerLaunchConfig

    def __post_init__(self) -> None:
        MineflayerMessage.__post_init__(self)
        _require_text("mineflayer_version", self.mineflayer_version)
        if self.mineflayer_version != MINEFLAYER_VERSION:
            raise MineflayerAdapterProtocolError(
                "unexpected Mineflayer version: "
                f"{self.mineflayer_version}; expected {MINEFLAYER_VERSION}"
            )
        if not isinstance(self.config, MineflayerLaunchConfig):
            raise MineflayerAdapterProtocolError(
                "adapter config must be MineflayerLaunchConfig"
            )


@dataclass(frozen=True, slots=True)
class MineflayerHomeAccess:
    level: str
    pad: tuple[int, int, int]
    present: bool
    forward_clear: bool

    def __post_init__(self):
        if (
            type(self.level) is not str or not re.fullmatch(r"[a-z0-9_.-]+:[a-z0-9_./-]+", self.level)
            or type(self.pad) is not tuple or len(self.pad) != 3
            or any(type(cell) is not int for cell in self.pad)
            or abs(self.pad[1]) > 2048 or max(abs(self.pad[0]), abs(self.pad[2])) > 29_999_980
            or type(self.present) is not bool or type(self.forward_clear) is not bool
            or self.present and self.forward_clear
        ):
            raise MineflayerAdapterProtocolError("unconfirmed home access")


def _registry_distance(a: MineflayerPosition, b: MineflayerPosition) -> float:
    # Match the existing native registry's additions at its inclusive radius boundary.
    dx, dy, dz = a.x - b.x, a.y - b.y, a.z - b.z
    return math.sqrt(dx * dx + dy * dy + dz * dz)


def _bed_cell(cell):
    return type(cell) is tuple and len(cell) == 3 and all(
        type(n) is int and abs(n) <= (2048 if i == 1 else 29_999_980)
        for i, n in enumerate(cell)
    )


@dataclass(frozen=True, slots=True)
class MineflayerSleepView:
    bed: tuple[int, int, int] | None  # one currently admissible head block
    sleeping: bool | None
    at: tuple[int, int, int] | None  # server-observed sleep position, not a reachable-bed estimate
    safe: bool

    def __post_init__(self):
        if (
            type(self.safe) is not bool or (self.sleeping is not None and type(self.sleeping) is not bool)
            or any(cell is not None and not _bed_cell(cell) for cell in (self.bed, self.at))
            or (self.at is not None) != (self.sleeping is True)
            or self.bed is not None and (not self.safe or self.sleeping is True)
        ):
            raise MineflayerAdapterProtocolError("invalid bed/sleep observation")


@dataclass(frozen=True, slots=True)
class MineflayerObservation(MineflayerMessage):
    kind: str
    snapshot: MineflayerSnapshot
    request_id: str | None = None
    bed_reachable: bool | None = None
    home_present: bool | None = None
    home_access: MineflayerHomeAccess | None = None
    sleep: MineflayerSleepView | None = None
    current_home: CurrentHome | None = None
    shelter_geometry: ShelterGeometry | None = None

    def __post_init__(self) -> None:
        MineflayerMessage.__post_init__(self)
        if self.kind not in _OBSERVATION_KINDS:
            raise MineflayerAdapterProtocolError(
                f"unsupported observation kind: {self.kind}"
            )
        if not isinstance(self.snapshot, MineflayerSnapshot):
            raise MineflayerAdapterProtocolError(
                "observation snapshot must be MineflayerSnapshot"
            )
        if self.snapshot.display_names and self.kind in {"death", "respawn"}:
            raise MineflayerAdapterProtocolError("retired display name observation")
        if self.current_home is not None and (
            type(self.current_home) is not CurrentHome or self.snapshot.actor is None
            or self.snapshot.health <= 0 or self.kind in {"death", "respawn"}
            or self.snapshot.observed_objects is not None
            and self.snapshot.observed_objects.scope != self.current_home.scope
            or self.snapshot.environment_cells and any(
                cell.key[:2] != self.current_home.scope for cell in self.snapshot.environment_cells)
        ):
            raise MineflayerAdapterProtocolError("unmatched current home")
        shelter = self.shelter_geometry
        if shelter is not None and (
            type(shelter) is not ShelterGeometry or self.snapshot.actor is None
            or shelter.anchor != tuple(math.floor(v) for v in (self.snapshot.position.x, self.snapshot.position.y, self.snapshot.position.z))
            or self.snapshot.health <= 0 or self.kind in {"death", "respawn"}
            or self.snapshot.observed_objects is not None
            and self.snapshot.observed_objects.scope != shelter.scope
            or self.snapshot.environment_cells and any(
                cell.key[:2] != shelter.scope for cell in self.snapshot.environment_cells)
        ):
            raise MineflayerAdapterProtocolError("unmatched shelter geometry")
        direct = self.snapshot.reflex_input
        if (direct is not None or self.snapshot.reflex_input_refusal is not None) and (
                self.kind != "probe" or not isinstance(self.request_id, str)
                or not self.request_id.endswith(":before") or self.snapshot.health <= 0
                or self.snapshot.actor.spawn_seq >= self.seq
                or direct is not None and (not direct.valid(self.seq)
                    or direct.source_seq != self.seq)):
            raise MineflayerAdapterProtocolError("reflex input outside matching probe")
        stop_proof = self.snapshot.control_release
        if stop_proof is not None:
            request = self.request_id
            match = re.fullmatch(
                re.escape(stop_proof.action_id[:-5]) + r":after:(0|[1-9][0-9]{0,2})", request
            ) if isinstance(request, str) else None
            if (self.kind != "probe" or match is None or int(match[1]) > 127
                    or self.snapshot.health <= 0 or not stop_proof.actor.spawn_seq < self.seq < 2**53):
                raise MineflayerAdapterProtocolError("MOVE control release outside linked live probe")
        if self.snapshot.defense_used is not None:
            if (self.kind != "probe" or self.request_id is None or
                    not (self.request_id.endswith(":effect_release:brace_item")
                         or re.search(r":after:[0-9]+$", self.request_id))):
                raise MineflayerAdapterProtocolError("uncorrelated shield observation")
        effect_release = self.snapshot.effect_release
        if effect_release is not None:
            base, _, effect = effect_release.action_id.rpartition(":")
            exact_probe = self.kind == "probe" and self.request_id == base + ":effect_release:" + effect
            passive = self.kind in PASSIVE_EFFECT_RELEASE_KINDS and self.request_id is None
            if (not (exact_probe or passive)
                    or self.snapshot.health <= 0 or not effect_release.actor.spawn_seq < self.seq < 2**53):
                raise MineflayerAdapterProtocolError("effect release outside linked live probe")
        retired = self.snapshot.retired_body
        if retired is not None and (
            self.kind != "spawn" or self.request_id is not None or self.snapshot.health <= 0
            or self.snapshot.actor.spawn_seq != self.seq
        ):
            raise MineflayerAdapterProtocolError("retired body outside fresh spawn")
        if any(entity.born_seq is not None and entity.born_seq > self.seq
               for entity in self.snapshot.nearby_entities):
            raise MineflayerAdapterProtocolError("future entity birth")
        if self.snapshot.actor is not None and any(
            entity.born_seq is not None and 0 < entity.born_seq < self.snapshot.actor.spawn_seq
            for entity in self.snapshot.nearby_entities
        ):
            raise MineflayerAdapterProtocolError("entity birth outside current body")
        gather = self.snapshot.gather
        if gather is not None and (
            not isinstance(gather, GatherObservation)
            or self.kind != "probe" or self.snapshot.actor is None or self.snapshot.health <= 0
            or not gather.witness.endswith(":before")
            or self.request_id not in (
                f"{gather.witness[:-7]}:after:{i}" for i in range(5)
            )
            or any(c.born_seq >= self.seq for c in gather.collected)
        ):
            raise MineflayerAdapterProtocolError("gather proof outside matching body probe")
        release = self.snapshot.release
        if release is not None:
            if self.snapshot.actor is None or self.snapshot.health <= 0 or self.kind in ("death", "respawn"):
                raise MineflayerAdapterProtocolError("DROP view outside current body observation")
            proof = release.readback
            if proof is not None and (
                self.kind != "probe" or proof.born_seq >= self.seq or release.slot is not None
                or self.request_id not in (f"{proof.witness[:-7]}:after:{i}" for i in range(5))
            ):
                raise MineflayerAdapterProtocolError("DROP evidence outside matching body probe")
        if self.snapshot.agro is not None:
            view = qualified_view(self.snapshot)
            if view is None or self.kind in ("death", "respawn") or (
                view.readback is not None and (
                    self.kind != "probe" or self.request_id not in (
                        f"{view.readback.witness[:-7]}:after:{i}" for i in range(5)
                    )
                )
            ):
                raise MineflayerAdapterProtocolError("agriculture evidence outside current body probe")
        cells = self.snapshot.environment_cells
        focus = self.snapshot.look_focus
        if focus is not None:
            actor = self.snapshot.actor
            nearby = {row.entity_id for row in self.snapshot.nearby_entities}
            objects, surface = self.snapshot.observed_objects, focus.front_surface
            repeated_surface = objects is not None and surface is not None and any(
                (row.block, row.x, row.y, row.z) == (surface.block, surface.x, surface.y, surface.z)
                for row in objects.blocks
            )
            repeated_terrain = objects is not None and any(
                (block.x, block.y, block.z) == row.cell
                for block in objects.blocks for row in focus.terrain
            )
            if (
                actor is None or actor.spawn_seq > self.seq or self.snapshot.health <= 0
                # LOOK is positive-only and has a separate current pose witness.
                # Incomplete nearby coverage does not make a read a physical grant.
                or self.kind in ("death", "respawn", "forcedMove")
                or not valid_look_view(focus, self.seq)
                or any(cell.key[:2] != focus.scope for cell in cells)
                or (self.snapshot.observed_objects is not None
                    and self.snapshot.observed_objects.scope != focus.scope)
                or repeated_surface or repeated_terrain
                or any(row.entity_id in nearby or row.entity_id == actor.entity_id
                       or row.born_seq < actor.spawn_seq for row in focus.entities)
                or (focus.witness is not None and (
                    self.kind != "probe" or self.request_id != f"{focus.witness[:-7]}:after:0"
                ))
            ):
                raise MineflayerAdapterProtocolError("LOOK view outside matching live body probe")
        if (
            (cells and (
                self.snapshot.actor is None or self.snapshot.health <= 0
                or self.kind in ("death", "respawn")
            ))
            or (self.kind == "surroundings" and not any(cell.kind == "air" for cell in cells))
        ):
            raise MineflayerAdapterProtocolError("environment cell outside live body observation")
        objects = self.snapshot.observed_objects
        if objects is not None:
            actor = self.snapshot.actor
            rows = self.snapshot.nearby_entities
            if (
                actor is None or actor.spawn_seq > self.seq
                or self.snapshot.health <= 0 or self.kind in ("death", "respawn")
                or not valid_observed_objects(objects, self.seq)
                or any(cell.key[:2] != objects.scope for cell in cells)
                or any(
                    drop.entity_id == actor.entity_id
                    or sum(row.entity_id == drop.entity_id for row in rows) != 1
                    or not any(
                        row.entity_id == drop.entity_id and row.name == "item"
                        and row.entity_type == "other"
                        and row.distance <= self.snapshot.nearby_entities_coverage.max_distance
                        and _registry_distance(row.position, self.snapshot.position)
                        <= self.snapshot.nearby_entities_coverage.max_distance
                        for row in rows
                    )
                    for drop in objects.drops
                )
            ):
                raise MineflayerAdapterProtocolError("objects outside live body observation")
        if self.bed_reachable is not None and (
            type(self.bed_reachable) is not bool or self.snapshot.actor is None
            or self.snapshot.health <= 0 or self.kind in ("death", "respawn")
        ):
            raise MineflayerAdapterProtocolError("unconfirmed bed observation")
        if self.sleep is not None and (
            type(self.sleep) is not MineflayerSleepView or self.snapshot.actor is None
            or self.snapshot.health <= 0 or self.kind in ("death", "respawn")
            or self.sleep.safe and (not self.snapshot.nearby_ready
                                   or self.snapshot.nearby_entities_coverage.truncated)
            or self.sleep.bed is not None and (
                self.snapshot.time is None or not 12541 <= self.snapshot.time.time_of_day <= 23458
                or any(abs(a - math.floor(b)) > 2 for a, b in zip(
                    self.sleep.bed, (self.snapshot.position.x, self.snapshot.position.y,
                                     self.snapshot.position.z), strict=True))
            )
        ):
            raise MineflayerAdapterProtocolError("unconfirmed sleeping body")
        if self.home_present is not None and (
            self.home_present is not True or self.snapshot.actor is None
            or not self.snapshot.nearby_ready or self.snapshot.health <= 0
            or self.kind != "shelter"
        ):
            raise MineflayerAdapterProtocolError("unconfirmed Paper shelter observation")
        access = self.home_access
        if access is not None:
            p = self.snapshot.position
            if (
                type(access) is not MineflayerHomeAccess or self.home_present is not None
                or self.snapshot.actor is None or not self.snapshot.nearby_ready
                or self.snapshot.health <= 0 or self.kind in ("spawn", "forcedMove", "death", "respawn")
                or (self.snapshot.footing is not None and self.snapshot.footing.leg is None)
                or p.y != access.pad[1]
            ):
                raise MineflayerAdapterProtocolError("unconfirmed home access source")
            distance = abs(math.floor(p.x) - access.pad[0]) + abs(math.floor(p.z) - access.pad[2])
            if distance != (0 if access.present else 1):
                raise MineflayerAdapterProtocolError("home access does not match the body cell")
        step, row = self.snapshot.footing, self.snapshot
        if step is not None and (
            row.actor is None or not row.actor.spawn_seq <= step.source_seq <= self.seq
            or not row.nearby_ready or row.nearby_entities_coverage.truncated
            or (step.walk is None and (
                row.nearby_entities or row.nearby_entities_coverage.candidate_count != 0
            ))
            or not row.health or row.time is None or self.kind in ("death", "respawn")
        ):
            raise MineflayerAdapterProtocolError("unconfirmed adjacent footing")
        destination = step.walk.destination if step is not None and step.walk is not None else None
        if destination is not None and (
            not valid_walk_destination(destination, step.source_seq)
            or destination.seq < row.actor.spawn_seq
            or (destination.subject is not None and destination.subject.entity_id == row.actor.entity_id)
        ):
            raise MineflayerAdapterProtocolError("MOVE destination outside the current body")
        if step is not None and step.walk is not None and not step.issued:
            drops = [d for d in (*step.walk.fixed_destinations, destination)
                     if d is not None and d.kind == "descent"]
            pos = row.position
            if any(pos.y != math.floor(pos.y) or d.drop_height != pos.y - d.y
                   or abs(math.floor(pos.x) - d.x) + abs(math.floor(pos.z) - d.z) != 1
                   for d in drops):
                raise MineflayerAdapterProtocolError("descent not bound to current adjacent landing")
            local = [d for d in (*step.walk.fixed_destinations, destination)
                     if d is not None and d.kind == "step"]
            if any(pos.y != math.floor(pos.y) or not -3 <= d.y - pos.y <= 1
                   or abs(math.floor(pos.x) - d.x) + abs(math.floor(pos.z) - d.z) != 1
                   for d in local):
                raise MineflayerAdapterProtocolError("step not bound to current adjacent landing")
        if step is not None and step.walk is not None and (
            not valid_approaches(step.walk.approaches, self.seq)
            or not valid_fixed_destinations(step.walk.fixed_destinations, step.source_seq)
            or any(dest.seq < row.actor.spawn_seq for dest in step.walk.fixed_destinations)
            or step.issued and bool(step.walk.approaches or step.walk.frontiers or step.walk.frontiers_checked or step.walk.fixed_destinations)
            or any(dest.seq < row.actor.spawn_seq or dest.subject.born_seq < row.actor.spawn_seq
                   or dest.subject.entity_id == row.actor.entity_id
                   or dest.source == "nearby" and not any(
                       e.entity_id == dest.subject.entity_id and e.born_seq == dest.subject.born_seq
                       and e.name == dest.kind and not e.protected and (
                           math.floor(e.position.x), math.floor(e.position.y), math.floor(e.position.z)
                       ) == dest.cell for e in row.nearby_entities
                   )
                   or dest.kind == "item" and (
                       row.observed_objects is None or not any(
                           drop.key == (dest.subject.entity_id, dest.subject.born_seq)
                           and drop.item is not None for drop in row.observed_objects.drops
                       )
                   ) for dest in step.walk.approaches)
        ):
            raise MineflayerAdapterProtocolError("MOVE approaches outside the current body")
        status = row.destination_status
        if status is not None:
            binding = status.target.split(":")
            anchor = destination_anchor(status.target)
            selected_subject = subject_target(status.target)
            p = row.position
            request = self.request_id or ""
            final = request.endswith(":next")
            watch = re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._:-]*:watch:(0|[1-9][0-9]{0,2})", request)
            if (
                self.kind != "probe" or not (final or (watch and int(watch[1]) <= 127))
                or row.actor is None or not row.actor.spawn_seq <= anchor < self.seq
                or row.health <= 0
                or status.collection is not None and (
                    not final or not status.collection.valid(self.seq)
                    or status.collection.born_seq < row.actor.spawn_seq
                    or status.collection.entity_id == row.actor.entity_id
                )
                or status.next_walk is not None and not final
                or status.subject is not None and (
                    not final or not status.subject.valid(anchor)
                    or selected_subject is not None and selected_subject != status.subject.subject
                    or status.subject.entity_id == row.actor.entity_id
                    or not any(
                        entity.entity_id == status.subject.entity_id
                        and (math.floor(entity.position.x), math.floor(entity.position.y),
                             math.floor(entity.position.z)) == status.subject.cell
                        for entity in row.nearby_entities
                    )
                )
                or final and status.status == "ARRIVED" and (
                    not row.nearby_ready or row.nearby_entities_coverage.truncated
                    or status.subject is not None and (
                        p.y != status.subject.y
                        or not status.subject.reached(tuple(map(math.floor, (p.x, p.y, p.z))),
                                                      tracked_identity=selected_subject is not None or any(
                                                          e.entity_id == status.subject.entity_id and e.born_seq is not None
                                                          for e in row.nearby_entities))
                        or any(
                            entity.entity_id == status.subject.entity_id and (
                                selected_subject is not None or entity.born_seq is not None
                            ) and (
                                entity.born_seq != status.subject.born_seq
                                or math.floor(entity.position.y) != math.floor(p.y)
                                or math.dist((p.x, p.y, p.z),
                                             (entity.position.x, entity.position.y, entity.position.z))
                                > (.8 if entity.name == "item" else 3)
                            ) for entity in row.nearby_entities
                        )
                        or any(
                            entity.entity_id == status.subject.entity_id and entity.name == "item"
                            and math.dist((p.x, p.y, p.z), (entity.position.x, entity.position.y, entity.position.z)) > .8
                            for entity in row.nearby_entities
                        )
                    )
                    or selected_subject is not None and status.subject is None
                    or status.subject is None and len(binding) == 5 and (
                        p.y != int(binding[3]) or max(abs(math.floor(p.x) - int(binding[2])),
                                                      abs(math.floor(p.z) - int(binding[4]))) > 2
                    )
                )
            ):
                raise MineflayerAdapterProtocolError("MOVE destination status outside its final probe")
        if self.request_id is not None:
            _require_probe_request_id(self.request_id)
            if self.kind != "probe":
                raise MineflayerAdapterProtocolError(
                    "request_id is only supported on probe observations"
                )


def plain_line(value: object) -> bool:
    return (
        isinstance(value, str)
        and bool(value.strip())
        and value.isprintable()
        and "§" not in value
        and len(value.encode("utf-16-le")) <= 512
    )


@dataclass(frozen=True, slots=True)
class MineflayerChatInput(MineflayerMessage):
    sender: str | None
    text: str

    def __post_init__(self):
        MineflayerMessage.__post_init__(self)
        if isinstance(self.text, str):
            normalized = "".join(
                " " if unicodedata.category(c) == "Zs" else c for c in self.text
            )
            object.__setattr__(self, "text", normalized)
        if not plain_line(self.text) or self.seq < 1:
            raise MineflayerAdapterProtocolError("invalid public chat text")
        if self.sender is not None and (
            not isinstance(self.sender, str)
            or not re.fullmatch(r"[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}", self.sender)
        ):
            raise MineflayerAdapterProtocolError("invalid public chat source")


@dataclass(frozen=True, slots=True)
class IgnoredSpeech(MineflayerMessage):
    """Unsupported dialogue data; preserve stream identity, not malformed text."""


@dataclass(frozen=True, slots=True)
class MineflayerChatResult(MineflayerMessage):
    request_id: str
    input_seq: int
    status: str

    def __post_init__(self):
        MineflayerMessage.__post_init__(self)
        _require_probe_request_id(self.request_id)
        _require_seq(self.input_seq)
        if self.status not in ("SENT", "REJECTED", "UNKNOWN") or not 0 < self.input_seq < self.seq:
            raise MineflayerAdapterProtocolError("invalid public send result")


@dataclass(frozen=True, slots=True)
class MineflayerEntityHurt(MineflayerMessage):
    entity_id: int
    source_entity_id: int | None
    actor_entity_id: int
    witness: str | None = None

    def __post_init__(self) -> None:
        MineflayerMessage.__post_init__(self)
        _require_non_negative_int("hurt entity_id", self.entity_id)
        if self.witness is not None:
            _require_probe_request_id(self.witness)
            if self.actor_entity_id != self.source_entity_id or self.actor_entity_id == self.entity_id:
                raise MineflayerAdapterProtocolError("contradictory actor attribution")
        if self.source_entity_id is not None:
            _require_non_negative_int(
                "hurt source_entity_id",
                self.source_entity_id,
            )
        _require_non_negative_int(
            "hurt actor_entity_id",
            self.actor_entity_id,
        )


@dataclass(frozen=True, slots=True)
class MineflayerItemCollection(MineflayerMessage):
    fact: ScopedItemCollection

    @property
    def actor(self):
        return MineflayerActor(self.fact.collector_id, self.fact.body_spawn)

    def __post_init__(self):
        MineflayerMessage.__post_init__(self)
        if type(self.fact) is not ScopedItemCollection or not self.fact.valid(self.seq):
            raise MineflayerAdapterProtocolError("invalid passive item collection")


@dataclass(frozen=True, slots=True)
class MineflayerSelfDamage(MineflayerMessage):
    # A direct incoming occurrence, never a health meter or effect receipt.

    actor: MineflayerActor
    source_entity_id: int | None
    source_seen_since: int | None

    def __post_init__(self) -> None:
        MineflayerMessage.__post_init__(self)
        if not isinstance(self.actor, MineflayerActor) or self.actor.spawn_seq >= self.seq:
            raise MineflayerAdapterProtocolError("invalid Self damage victim")
        if self.source_entity_id is None and self.source_seen_since is None:
            return
        _require_non_negative_int("damage source entity", self.source_entity_id)
        _require_seq(self.source_seen_since)
        if (
            self.actor.entity_id == self.source_entity_id
            or not self.actor.spawn_seq <= self.source_seen_since < self.seq
        ):
            raise MineflayerAdapterProtocolError("invalid Self damage source")


@dataclass(frozen=True, slots=True)
class MineflayerAttackCue(MineflayerMessage):
    actor: MineflayerActor
    source_entity_id: int
    source_seen_since: int
    signal: str
    toward_self: bool | None = None

    def __post_init__(self) -> None:
        MineflayerMessage.__post_init__(self)
        _require_non_negative_int("cue source entity", self.source_entity_id)
        _require_seq(self.source_seen_since)
        if (not isinstance(self.actor, MineflayerActor)
                or self.actor.entity_id == self.source_entity_id
                or not self.actor.spawn_seq <= self.source_seen_since < self.seq
                or self.signal not in ("SWING", "INCOMING_MOTION", "INCOMING_OBJECT")
                or (self.signal != "SWING" and self.toward_self is not True)
                or (self.toward_self is not None and type(self.toward_self) is not bool)):
            raise MineflayerAdapterProtocolError("invalid attack cue")


@dataclass(frozen=True, slots=True)
class MineflayerEffectResult(MineflayerMessage):
    action_id: str
    effect: str
    result: str
    error: str | None
    dispatch: str | None = None
    authority_released: bool | None = None

    def __post_init__(self) -> None:
        MineflayerMessage.__post_init__(self)
        _require_text("action_id", self.action_id)
        if self.effect not in _EFFECTS:
            raise MineflayerAdapterProtocolError(
                f"unsupported effect result: {self.effect}"
            )
        if self.result not in _EFFECT_RESULTS:
            raise MineflayerAdapterProtocolError(
                f"unsupported effect result status: {self.result}"
            )
        if self.error is not None:
            _require_text("effect error", self.error)
        if self.result == "applied" and self.error is not None:
            raise MineflayerAdapterProtocolError(
                "applied effect result cannot carry an error"
            )
        if self.dispatch is not None and (
            self.dispatch != "NOT_APPLIED" or self.result != "rejected"
        ):
            raise MineflayerAdapterProtocolError("invalid definite non-application")
        if self.authority_released is not None and (
            self.authority_released is not True or self.dispatch is not None
            or self.effect not in {
                *CREATION_EFFECT.values(), *EQUIPMENT_WIRE_EFFECTS, *AGRO_EFFECTS.values(),
                DROP_EFFECT, "attack_entity", "swim_escape", "dig_block", "brace_item",
                "look_at_observed", "equip_item", "consume_held",
            }
        ):
            raise MineflayerAdapterProtocolError("invalid effect authority release")
        if self.authority_released and self.result != "applied" and self.effect in {
            "look_at_observed", "equip_item", "consume_held",
        }:
            raise MineflayerAdapterProtocolError("non-terminal rejected effect")
        if self.result == "rejected" and self.error is None:
            raise MineflayerAdapterProtocolError(
                "rejected effect result requires an error"
            )


@dataclass(frozen=True, slots=True)
class MineflayerConnectionEnd(MineflayerMessage):
    reason: str

    def __post_init__(self) -> None:
        MineflayerMessage.__post_init__(self)
        _require_text("connection end reason", self.reason)


@dataclass(frozen=True, slots=True)
class MineflayerAdapterErrorMessage(MineflayerMessage):
    message: str

    def __post_init__(self) -> None:
        MineflayerMessage.__post_init__(self)
        _require_text("adapter error message", self.message)


@dataclass(frozen=True, slots=True)
class MineflayerCommandError(MineflayerMessage):
    message: str

    def __post_init__(self) -> None:
        MineflayerMessage.__post_init__(self)
        _require_text("command error message", self.message)


@dataclass(frozen=True, slots=True)
class MineflayerRetiredObserve(MineflayerMessage):
    """Refused queued old-body read, not an observation or effect result."""
    request_id: str
    actor: MineflayerActor
    death_seq: int
    capture: str

    def __post_init__(self) -> None:
        MineflayerMessage.__post_init__(self)
        _require_probe_request_id(self.request_id)
        _require_seq(self.death_seq)
        if (type(self.actor) is not MineflayerActor or not 0 <= self.actor.entity_id < 2**53
                or not 0 < self.actor.spawn_seq < self.death_seq < self.seq < 2**53
                or self.capture not in ("BOUND_OLD", "DEAD_UNBOUND", "WIRE_BOUND")):
            raise MineflayerAdapterProtocolError("invalid retired observe scope")


@dataclass(frozen=True, slots=True)
class MineflayerRetiredEffect(MineflayerMessage):
    """Exact body-bound command refused before handler dispatch."""
    action_id: str
    effect: str
    actor: MineflayerActor
    death_seq: int
    capture: str

    def __post_init__(self):
        MineflayerMessage.__post_init__(self)
        _require_probe_request_id(self.action_id)
        _require_seq(self.death_seq)
        if (type(self.effect) is not str or self.effect not in _EFFECTS
                or type(self.actor) is not MineflayerActor
                or not 0 <= self.actor.entity_id < 2**53
                or not 0 < self.actor.spawn_seq < self.death_seq < self.seq < 2**53
                or self.capture != "WIRE_BOUND"):
            raise MineflayerAdapterProtocolError("invalid retired effect scope")


@dataclass(frozen=True, slots=True)
class MineflayerShutdownAck(MineflayerMessage):
    pass


MineflayerDecodedMessage = Union[
    MineflayerAdapterStarted,
    MineflayerObservation,
    MineflayerEntityHurt,
    MineflayerSelfDamage,
    MineflayerItemCollection,
    MineflayerAttackCue,
    MineflayerChatInput,
    IgnoredSpeech,
    MineflayerChatResult,
    MineflayerEffectResult,
    MineflayerConnectionEnd,
    MineflayerAdapterErrorMessage,
    MineflayerCommandError,
    MineflayerRetiredObserve,
    MineflayerRetiredEffect,
    MineflayerShutdownAck,
]


class MineflayerStreamDecoder:
    """Validate one bridge process stream without creating World authority."""

    def __init__(self) -> None:
        self._session_id: str | None = None
        self._next_seq = 0
        self._body_actor = self._last_death = self._last_stop = None
        self._move = self._life_view = self._creation = self._gather = "off"
        self._sleep = self._release = self._equipment = self._look = self._agro = self._menu = self._menu_extended = False

    @property
    def session_id(self) -> str | None:
        return self._session_id

    @property
    def next_seq(self) -> int:
        return self._next_seq

    def decode(self, line: str) -> MineflayerDecodedMessage:
        message = parse_mineflayer_line(
            line, move=self._move, life_view=self._life_view, creation=self._creation,
            gather=self._gather, sleep=self._sleep, release=self._release, equipment=self._equipment,
            look=self._look, agro=self._agro, menu=self._menu, menu_extended=self._menu_extended,
        )

        if self._session_id is None:
            if not isinstance(message, MineflayerAdapterStarted):
                raise MineflayerAdapterProtocolError(
                    "first bridge message must be adapter_started"
                )
            if message.seq != 0:
                raise MineflayerAdapterProtocolError(
                    "first bridge message must have seq 0"
                )
            self._session_id = message.session_id
            self._move = message.config.move
            self._life_view = message.config.life_view
            self._creation = message.config.creation
            self._gather = message.config.gather
            self._sleep = message.config.sleep
            self._release = message.config.release
            self._equipment = message.config.equipment
            self._look = message.config.look
            self._agro = message.config.agro
            self._menu = message.config.menu
            self._menu_extended = message.config.menu_extended
            self._next_seq = 1
            return message

        if isinstance(message, MineflayerAdapterStarted):
            raise MineflayerAdapterProtocolError("repeated adapter_started")
        if message.session_id != self._session_id:
            raise MineflayerAdapterProtocolError(
                "bridge session_id changed within one stream"
            )
        if message.seq != self._next_seq:
            raise MineflayerAdapterProtocolError(
                f"bridge sequence mismatch: expected {self._next_seq}, "
                f"got {message.seq}"
            )

        if isinstance(message, MineflayerObservation):
            snapshot = message.snapshot
            stop = snapshot.control_release
            if stop is not None and (self._last_stop != (stop.action_id, stop.actor)
                                     or self._body_actor != stop.actor):
                raise MineflayerAdapterProtocolError("control release has no matching stream STOP")
            if snapshot.effect_release is not None and self._body_actor != snapshot.effect_release.actor:
                raise MineflayerAdapterProtocolError("effect release has no matching stream body")
            retired = snapshot.retired_body
            if retired is not None and self._last_death != (retired.actor, retired.death_seq):
                raise MineflayerAdapterProtocolError("retired body has no matching stream death")
            if message.kind == "spawn":
                self._body_actor = snapshot.actor
                self._last_death = self._last_stop = None
            elif message.kind == "death":
                self._last_death = ((snapshot.actor, message.seq)
                                    if snapshot.actor is not None and snapshot.actor == self._body_actor else None)
                self._body_actor = self._last_stop = None
            elif message.kind == "respawn":
                self._body_actor = self._last_stop = None
            elif snapshot.actor is not None and snapshot.actor != self._body_actor:
                # The new facts do not retroactively qualify an unseen spawn.
                self._body_actor = self._last_stop = self._last_death = None
        elif isinstance(message, MineflayerEffectResult):
            self._last_stop = ((message.action_id, self._body_actor)
                               if message.effect == "clear_controls" and message.result == "applied"
                               and self._body_actor is not None else None)
        self._next_seq += 1
        return message


def _unique_object(pairs):
    value = dict(pairs)
    if len(value) != len(pairs):
        raise MineflayerAdapterProtocolError("duplicate JSON key")
    return value


def parse_mineflayer_line(
    line: str, *, move: str = "off", life_view: str = "off", creation: str = "off",
    gather: str = "off", sleep: bool = False, release: bool = False, equipment: bool = False,
    look: bool = False, agro: bool = False, menu: bool = False, menu_extended: bool = False,
) -> MineflayerDecodedMessage:
    if type(menu) is not bool or type(menu_extended) is not bool or menu_extended and not menu:
        raise MineflayerAdapterProtocolError("invalid menu scope")
    if type(agro) is not bool:
        raise MineflayerAdapterProtocolError("invalid agriculture scope")
    if type(release) is not bool:
        raise MineflayerAdapterProtocolError("unsupported DROP scope")
    if type(equipment) is not bool:
        raise MineflayerAdapterProtocolError("unsupported equipment scope")
    if type(look) is not bool:
        raise MineflayerAdapterProtocolError("invalid LOOK scope")
    if type(creation) is not str or creation not in CREATION_MODES:
        raise MineflayerAdapterProtocolError("unsupported creation scope")
    if gather not in ("off", *GATHER_MODES):
        raise MineflayerAdapterProtocolError("unsupported gather mode")
    if life_view not in ("off", *_LIFE_VIEWS):
        raise MineflayerAdapterProtocolError("unsupported life view")
    if move not in ("off", *_MOVE_MODES):
        raise MineflayerAdapterProtocolError("unsupported MOVE scope")
    if not isinstance(line, str) or not line.strip():
        raise MineflayerAdapterProtocolError(
            "Mineflayer bridge line must be non-empty text"
        )
    try:
        raw = json.loads(line, object_pairs_hook=_unique_object)
    except json.JSONDecodeError as exc:
        raise MineflayerAdapterProtocolError(
            f"Mineflayer bridge line is invalid JSON: {exc.msg}"
        ) from exc

    payload = _require_mapping("message", raw)
    message_type = _decoded_text("message type", payload.get("type"))
    session_id = _decoded_text("session_id", payload.get("session_id"))
    seq = _decoded_seq(payload.get("seq"))

    if message_type == "adapter_started":
        _require_exact_keys(
            "adapter_started",
            payload,
            {
                "type",
                "session_id",
                "seq",
                "mineflayer_version",
                "config",
            },
        )
        return MineflayerAdapterStarted(
            session_id=session_id,
            seq=seq,
            mineflayer_version=_decoded_text(
                "mineflayer_version",
                payload["mineflayer_version"],
            ),
            config=_decode_launch_config(payload["config"]),
        )

    if message_type == "observation":
        keys = {"type", "session_id", "seq", "kind", "snapshot"}
        if "request_id" in payload:
            keys.add("request_id")
            _require_probe_request_id(payload["request_id"])
        if life_view != "off":
            keys.add("life_view")
        if sleep:
            keys.add("sleep")
        _require_exact_keys("observation", payload, keys)
        bed_reachable = home_present = home_access = current_home = shelter_geometry = None
        if life_view != "off":
            view = _require_mapping("life view", payload["life_view"])
            fields = {"bed_reachable"}
            if life_view == "paper_home_v1":
                fields.add("home_present")
            elif life_view == PAPER_HOME_RETURN_VIEW:
                fields.add("home_access")
            if sleep and "current_home" in view:
                fields.add("current_home")
                if view["current_home"] is not None:
                    raw = _require_mapping("current home", view["current_home"])
                    _require_exact_keys("current home", raw, {"level","epoch","cell"})
                    try:
                        current_home = CurrentHome(raw["level"], raw["epoch"],
                            tuple(_require_list("current home cell", raw["cell"])))
                    except ValueError as exc:
                        raise MineflayerAdapterProtocolError("invalid current home") from exc
            if "shelter_geometry" in view and life_view == "v1":
                fields.add("shelter_geometry")
                if view["shelter_geometry"] is not None:
                    try:
                        shelter_geometry = ShelterGeometry.decode(view["shelter_geometry"])
                    except (ValueError, TypeError) as exc:
                        raise MineflayerAdapterProtocolError("invalid shelter geometry") from exc
            _require_exact_keys("life view", view, fields)
            bed_reachable = view["bed_reachable"]
            home_present = view.get("home_present")
            if view.get("home_access") is not None:
                raw_access = _require_mapping("home access", view["home_access"])
                _require_exact_keys("home access", raw_access, {"level", "pad", "present", "forward_clear"})
                pad = raw_access["pad"]
                if type(pad) is not list:
                    raise MineflayerAdapterProtocolError("home access pad must be a list")
                home_access = MineflayerHomeAccess(
                    raw_access["level"], tuple(pad), raw_access["present"], raw_access["forward_clear"],
                )
        if payload["kind"] == "shelter" and life_view not in ("paper_home_v1", PAPER_HOME_RETURN_VIEW):
            raise MineflayerAdapterProtocolError("Paper shelter view is not configured")
        if payload["kind"] == "crop" and not agro:
            raise MineflayerAdapterProtocolError("crop observation is not configured")
        if payload["kind"] == "sleep" and not sleep:
            raise MineflayerAdapterProtocolError("sleep observation is not configured")
        sleep_view = None
        if sleep and payload["sleep"] is not None:
            view = _require_mapping("sleep view", payload["sleep"])
            _require_exact_keys("sleep view", view, {"bed", "sleeping", "at", "safe"})

            def cell(key):
                return tuple(_require_list(key, view[key])) if view[key] is not None else None

            sleep_view = MineflayerSleepView(cell("bed"), view["sleeping"], cell("at"), view["safe"])
        return MineflayerObservation(
            session_id=session_id,
            seq=seq,
            kind=_decoded_text("observation kind", payload["kind"]),
            snapshot=_decode_snapshot(
                payload["snapshot"], move, creation, gather, release, equipment, look, agro, menu, menu_extended,
            ),
            request_id=payload.get("request_id"),
            bed_reachable=bed_reachable,
            home_present=home_present,
            home_access=home_access,
            sleep=sleep_view, current_home=current_home, shelter_geometry=shelter_geometry,
        )

    if message_type == "public_speech":
        _require_exact_keys("speech", payload, {"type", "session_id", "seq", "sender", "text"})
        try:
            return MineflayerChatInput(session_id, seq, payload["sender"], payload["text"])
        except MineflayerAdapterProtocolError:
            # Node and Python can ship different Unicode tables. Drop only
            # the unsupported utterance, not a physical reader or its WAL.
            return IgnoredSpeech(session_id, seq)

    if message_type == "chat_result":
        _require_exact_keys(
            "chat result", payload,
            {"type", "session_id", "seq", "input_seq", "request_id", "status"},
        )
        return MineflayerChatResult(
            session_id, seq, payload["request_id"], payload["input_seq"], payload["status"]
        )

    if message_type == "attack_cue":
        _require_exact_keys("attack_cue", payload, {
            "type", "session_id", "seq", "actor", "source_entity_id", "source_seen_since", "signal"
        } | (payload.keys() & {"toward_self"}))
        actor = _require_mapping("cue actor", payload["actor"])
        _require_exact_keys("cue actor", actor, {"entity_id", "spawn_seq"})
        return MineflayerAttackCue(session_id, seq, MineflayerActor(**actor),
                                  payload["source_entity_id"], payload["source_seen_since"], payload["signal"],
                                  payload.get("toward_self"))

    if message_type == "item_collection":
        _require_exact_keys("item_collection", payload, {"type", "session_id", "seq", "fact"})
        fact = _require_mapping("collection fact", payload["fact"])
        _require_exact_keys("collection fact", fact, {"collector_id", "body_spawn", "level", "epoch", "collection"})
        collected = _require_mapping("collection item", fact["collection"])
        _require_exact_keys("collection item", collected, {"entity_id", "born_seq", "item", "count"})
        return MineflayerItemCollection(session_id, seq,
            ScopedItemCollection(**{**fact, "collection": ItemCollection(**collected)}))

    if message_type == "self_damage":
        _require_exact_keys(
            "self_damage",
            payload,
            {"type", "session_id", "seq", "actor", "source_entity_id", "source_seen_since"},
        )
        actor = _require_mapping("damage actor", payload["actor"])
        _require_exact_keys("damage actor", actor, {"entity_id", "spawn_seq"})
        return MineflayerSelfDamage(
            session_id, seq, MineflayerActor(**actor),
            payload["source_entity_id"], payload["source_seen_since"],
        )

    if message_type == "entity_hurt":
        _require_exact_keys(
            "entity_hurt",
            payload,
            {
                "type",
                "session_id",
                "seq",
                "entity_id",
                "source_entity_id",
                "actor_entity_id",
            } | ({"witness"} if "witness" in payload else set()),
        )
        if "witness" in payload:
            _require_probe_request_id(payload["witness"])
        source_entity_id = payload["source_entity_id"]
        if source_entity_id is not None:
            source_entity_id = _decoded_non_negative_int(
                "hurt source_entity_id",
                source_entity_id,
            )
        return MineflayerEntityHurt(
            session_id=session_id,
            seq=seq,
            entity_id=_decoded_non_negative_int(
                "hurt entity_id",
                payload["entity_id"],
            ),
            source_entity_id=source_entity_id,
            witness=payload.get("witness"),
            actor_entity_id=_decoded_non_negative_int(
                "hurt actor_entity_id",
                payload["actor_entity_id"],
            ),
        )

    if message_type == "effect_result":
        _require_exact_keys(
            "effect_result",
            payload,
            {
                "type",
                "session_id",
                "seq",
                "action_id",
                "effect",
                "result",
                "error",
            } | ({"dispatch"} if "dispatch" in payload else set())
            | ({"authority_released"} if "authority_released" in payload else set()),
        )
        if "authority_released" in payload and payload["authority_released"] is not True:
            raise MineflayerAdapterProtocolError("invalid effect authority release")
        if "dispatch" in payload and payload["dispatch"] != "NOT_APPLIED":
            raise MineflayerAdapterProtocolError("invalid definite non-application")
        if payload["effect"] in MENU_EFFECTS.values() and not menu:
            raise MineflayerAdapterProtocolError("unavailable menu effect")
        if payload["effect"] in AGRO_EFFECTS.values() and not agro:
            raise MineflayerAdapterProtocolError("unavailable agriculture effect")
        if payload["effect"] in EQUIPMENT_WIRE_EFFECTS and not equipment:
            raise MineflayerAdapterProtocolError("unavailable equipment effect")
        if payload["effect"] in CREATION_EFFECT.values() and payload["effect"] not in {
            CREATION_EFFECT[operation] for operation in CREATION_MODES[creation]
        }:
            raise MineflayerAdapterProtocolError("unavailable creation effect")
        if payload["effect"] == DROP_EFFECT and not release:
            raise MineflayerAdapterProtocolError("unavailable DROP effect")
        if (payload["effect"] == LOOK_EFFECT and not look) or (payload["effect"] == "look" and look):
            raise MineflayerAdapterProtocolError("unavailable LOOK effect")
        error = payload["error"]
        if error is not None:
            error = _decoded_text("effect error", error)
        return MineflayerEffectResult(
            session_id=session_id,
            seq=seq,
            action_id=_decoded_text("action_id", payload["action_id"]),
            effect=_decoded_text("effect", payload["effect"]),
            result=_decoded_text("effect result", payload["result"]),
            error=error,
            dispatch=payload.get("dispatch"),
            authority_released=payload.get("authority_released"),
        )

    if message_type == "connection_end":
        _require_exact_keys(
            "connection_end",
            payload,
            {"type", "session_id", "seq", "reason"},
        )
        return MineflayerConnectionEnd(
            session_id=session_id,
            seq=seq,
            reason=_decoded_text("connection end reason", payload["reason"]),
        )

    if message_type == "adapter_error":
        _require_exact_keys(
            "adapter_error",
            payload,
            {"type", "session_id", "seq", "message"},
        )
        return MineflayerAdapterErrorMessage(
            session_id=session_id,
            seq=seq,
            message=_decoded_text("adapter error message", payload["message"]),
        )

    if message_type == "command_error":
        _require_exact_keys(
            "command_error",
            payload,
            {"type", "session_id", "seq", "message"},
        )
        return MineflayerCommandError(
            session_id=session_id,
            seq=seq,
            message=_decoded_text("command error message", payload["message"]),
        )

    if message_type == "retired_observe":
        _require_exact_keys("retired_observe", payload,
                            {"type", "session_id", "seq", "request_id", "actor", "death_seq", "capture"})
        actor = _require_mapping("retired observe actor", payload["actor"])
        _require_exact_keys("retired observe actor", actor, {"entity_id", "spawn_seq"})
        return MineflayerRetiredObserve(session_id, seq, payload["request_id"],
                                       MineflayerActor(**actor), payload["death_seq"], payload["capture"])

    if message_type == "retired_effect":
        _require_exact_keys("retired_effect", payload, {
            "type", "session_id", "seq", "action_id", "effect", "actor", "death_seq", "capture"
        })
        actor = _require_mapping("retired effect actor", payload["actor"])
        _require_exact_keys("retired effect actor", actor, {"entity_id", "spawn_seq"})
        return MineflayerRetiredEffect(session_id, seq, payload["action_id"], payload["effect"],
                                      MineflayerActor(**actor), payload["death_seq"], payload["capture"])

    if message_type == "shutdown_ack":
        _require_exact_keys(
            "shutdown_ack",
            payload,
            {"type", "session_id", "seq"},
        )
        return MineflayerShutdownAck(session_id=session_id, seq=seq)

    raise MineflayerAdapterProtocolError(
        f"unsupported Mineflayer bridge message type: {message_type}"
    )


def encode_set_control(
    action_id: str, *, control: str, state: bool, pulse_ms: int | None = None
) -> str:
    _require_text("action_id", action_id)
    if control not in _CONTROLS:
        raise MineflayerAdapterProtocolError(f"unsupported Mineflayer control: {control}")
    if not isinstance(state, bool):
        raise MineflayerAdapterProtocolError("Mineflayer control state must be boolean")
    command = {
        "type": "effect",
        "action_id": action_id,
        "effect": "set_control",
        "control": control,
        "state": state,
    }
    if pulse_ms is not None:
        if (
            type(pulse_ms) is not int
            or pulse_ms != 200
            or not state
            or control not in ("forward", "back", "left", "right")
        ):
            raise MineflayerAdapterProtocolError("timed MOVE requires a 200 ms directional start")
        command["pulse_ms"] = pulse_ms
    return _encode_command(command)


def encode_clear_controls(action_id: str) -> str:
    _require_text("action_id", action_id)
    return _encode_command(
        {
            "type": "effect",
            "action_id": action_id,
            "effect": "clear_controls",
        }
    )


def encode_equip_item(action_id: str, *, item_name: str) -> str:
    _require_text("action_id", action_id)
    _require_text("item_name", item_name)
    return _encode_command(
        {
            "type": "effect",
            "action_id": action_id,
            "effect": "equip_item",
            "item_name": item_name,
        }
    )


def encode_consume_held(action_id: str) -> str:
    _require_text("action_id", action_id)
    return _encode_command(
        {
            "type": "effect",
            "action_id": action_id,
            "effect": "consume_held",
        }
    )


def encode_look(
    action_id: str,
    *,
    yaw: float,
    pitch: float,
) -> str:
    _require_text("action_id", action_id)
    _require_number("yaw", yaw)
    _require_number("pitch", pitch)
    return _encode_command(
        {
            "type": "effect",
            "action_id": action_id,
            "effect": "look",
            "yaw": yaw,
            "pitch": pitch,
        }
    )


def encode_attack_entity(action_id: str, *, entity_id: int) -> str:
    _require_text("action_id", action_id)
    _require_non_negative_int("entity_id", entity_id)
    return _encode_command(
        {
            "type": "effect",
            "action_id": action_id,
            "effect": "attack_entity",
            "entity_id": entity_id,
        }
    )


def _require_probe_request_id(value: object) -> None:
    if not isinstance(value, str) or not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._:-]{0,127}", value):
        raise MineflayerAdapterProtocolError("probe request_id must be 1..128 ASCII identifier characters")


def _require_dig_cell(cell) -> None:
    if type(cell) not in (tuple, list) or len(cell) != 3 or not all(
        type(n) is int and abs(n) <= (2048 if i == 1 else 30_000_000)
        for i, n in enumerate(cell)
    ):
        raise MineflayerAdapterProtocolError("invalid dig cell")


def encode_dig_block(action_id: str, *, cell: tuple[int, int, int], witness: str) -> str:
    _require_probe_request_id(action_id)
    _require_probe_request_id(witness)
    _require_dig_cell(cell)
    return _encode_command(dict(
        type="effect", action_id=action_id, effect="dig_block", cell=cell, witness=witness,
    ))


def encode_cancel_dig(action_id: str, *, witness: str) -> str:
    _require_probe_request_id(action_id)
    _require_probe_request_id(witness)
    return _encode_command(dict(type="cancel_dig", action_id=action_id, witness=witness))


def encode_agro(action_id: str, *, witness: str, cancel: bool = False, target: str | None = None) -> str:
    _require_probe_request_id(witness)
    _require_probe_request_id(action_id)
    effect = action_id.rsplit(":", 1)[-1]
    if (
        effect not in AGRO_EFFECTS.values() or type(cancel) is not bool
        or not witness.endswith(":before") or action_id != witness[:-7] + ":" + effect
    ):
        raise MineflayerAdapterProtocolError("invalid agriculture effect binding")
    if target is not None and (cancel or type(target) is not str or not 0 < len(target) <= 250):
        raise MineflayerAdapterProtocolError("invalid selected agriculture target")
    params = dict(action_id=action_id, witness=witness)
    if target is not None:
        params["target"] = target
    return _encode_command(
        dict(params, type="cancel_agro") if cancel else dict(params, type="effect", effect=effect)
    )


def encode_drop(action_id: str, *, witness: str, cancel: bool = False, target=None) -> str:
    _require_probe_request_id(action_id)
    _require_probe_request_id(witness)
    if type(cancel) is not bool or not witness.endswith(":before") or action_id != witness[:-7] + ":" + DROP_EFFECT:
        raise MineflayerAdapterProtocolError("invalid DROP effect binding")
    base = dict(action_id=action_id, witness=witness)
    return _encode_command(
        dict(base, type="cancel_drop") if cancel else dict(base, type="effect", effect=DROP_EFFECT, **({"target": target} if target is not None else {}))
    )


def bind_witness(
    encoded: str, witness: str | None, *, remaining: float | None = None,
    seen_since: int | None = None, step_seq: int | None = None, move: str = "off",
    destination: str | None = None,
) -> str:
    """Bind a native effect to the most recent probe of this body, not just its numeric ID."""
    if witness is None:
        if any(value is not None for value in (remaining, seen_since, step_seq, destination)):
            raise MineflayerAdapterProtocolError("native target must be bound to a probe")
        return encoded
    _require_probe_request_id(witness)
    message = json.loads(encoded)
    if message.get("type") != "effect" or message.get("effect") not in (
        "set_control", "clear_controls", "equip_item", "consume_held", "attack_entity"
    ):
        raise MineflayerAdapterProtocolError("unsupported witnessed effect")
    if message["effect"] == "attack_entity":
        _require_non_negative_int("seen_since", seen_since)
        message["seen_since"] = seen_since
    elif seen_since is not None:
        raise MineflayerAdapterProtocolError("unexpected NPC generation")
    if remaining is not None:
        _require_non_negative_number("remaining", remaining)
        if message.get("effect") != "set_control" or message.get("pulse_ms") != 200:
            raise MineflayerAdapterProtocolError("approach requires a timed MOVE")
        message["remaining"] = remaining
    if step_seq is not None:
        step_controls = _WALK_CONTROLS if move == OBSERVED_STEPS else (
            ("forward", "back") if move == HOME_CORRIDOR else ("forward",)
        )
        if (
            type(step_seq) is not int or not 0 < step_seq < 2**53 or remaining is None
            or message.get("control") not in step_controls or message.get("state") is not True
        ):
            raise MineflayerAdapterProtocolError("invalid adjacent MOVE binding")
        message["step_seq"] = step_seq
    if destination is not None:
        if (
            move != OBSERVED_STEPS
            or not (valid_destination_target(destination) or valid_frontier_target(destination))
            or step_seq is None or subject_target(destination) is None and destination_anchor(destination) > step_seq
            or valid_frontier_target(destination) and (
                int(destination.split(":", 2)[1]) != step_seq
                or len(destination.split(":")) == 4 and destination.split(":")[2] != message.get("control")
            )
            or message.get("effect") != "set_control" or message.get("state") is not True
            or message.get("pulse_ms") != 200 or remaining is None
            or not witness.endswith(":before") or message.get("action_id") != witness[:-7] + ":start"
        ):
            raise MineflayerAdapterProtocolError("invalid witnessed destination MOVE")
        _require_probe_request_id(message["action_id"])
        message["destination"] = destination
    return _encode_command(dict(message, witness=witness))


def encode_brace_effect(action_id: str, witness: str) -> str:
    _require_probe_request_id(action_id)
    _require_probe_request_id(witness)
    if not witness.endswith(":before") or action_id != witness[:-7] + ":brace_item":
        raise MineflayerAdapterProtocolError("invalid witnessed BRACE")
    return _encode_command(dict(type="effect", action_id=action_id, effect="brace_item", witness=witness))


def encode_swim_effect(action_id: str, witness: str, target: str, *, emergency=False) -> str:
    _require_probe_request_id(action_id)
    _require_probe_request_id(witness)
    if (type(emergency) is not bool or emergency and target != "surface"
            or target not in ("surface","shore") or not witness.endswith(":before")
            or action_id != witness[:-7]+":swim_escape"):
        raise MineflayerAdapterProtocolError("invalid aquatic MOVE effect")
    return _encode_command(dict(type="effect",action_id=action_id,effect="swim_escape",witness=witness,target=target,
                                **({"emergency":True} if emergency else {})))


def _decode_water_state(value):
    row=_require_mapping("water_state",value)
    _require_exact_keys("water_state",row,{"submerged","in_water","grounded","escape"}
                        | (set(row) & {"escape_status","return_status","return_distance"}))
    return MineflayerWaterState(row["submerged"],row["in_water"],row["grounded"],row["escape"],
                               row.get("escape_status"),row.get("return_status"),row.get("return_distance"))


def encode_sleep_effect(action_id: str, effect: str, *, witness: str, bed=None) -> str:
    _require_probe_request_id(action_id)
    _require_probe_request_id(witness)
    command = dict(type="effect", action_id=action_id, effect=effect, witness=witness)
    if effect == "sleep_at_bed" and _bed_cell(bed):
        command["bed"] = bed
    elif effect != "wake_self" or bed is not None:
        raise MineflayerAdapterProtocolError("invalid sleep effect")
    return _encode_command(command)


def encode_chat_reply(request_id: str, input_seq: int, text: str, expires_at: int) -> str:
    _require_probe_request_id(request_id)
    _require_seq(input_seq)
    if (
        not plain_line(text)
        or text.lstrip().startswith("/")
        or input_seq < 1
        or type(expires_at) is not int
        or expires_at <= 0
    ):
        raise MineflayerAdapterProtocolError("invalid public reply")
    return _encode_command(dict(
        type="chat_reply", request_id=request_id, input_seq=input_seq,
        text=text, expires_at=expires_at,
    ))


def encode_equipment(action_id: str, effect: str, witness: str, *, target=None) -> str:
    _require_probe_request_id(witness)
    if (
        effect not in EQUIPMENT_WIRE_EFFECTS or not witness.endswith(":before")
        or action_id != witness[:-7] + ":" + effect
    ):
        raise MineflayerAdapterProtocolError("invalid equipment effect binding")
    return _encode_command(dict(type="effect", action_id=action_id, effect=effect, witness=witness, **({"target": target} if target is not None else {})))


def encode_cancel_equipment(action_id: str, *, witness: str) -> str:
    _require_probe_request_id(witness)
    if not witness.endswith(":before") or not any(
        action_id == witness[:-7] + ":" + effect for effect in EQUIPMENT_WIRE_EFFECTS
    ):
        raise MineflayerAdapterProtocolError("invalid equipment cancellation binding")
    return _encode_command(dict(type="cancel_equipment", action_id=action_id, witness=witness))


def encode_observed_look(action_id: str, witness: str, direction: str = "forward") -> str:
    _require_probe_request_id(witness)
    expected = witness.removesuffix(":before") + ":" + LOOK_EFFECT
    if not witness.endswith(":before") or action_id != expected:
        raise MineflayerAdapterProtocolError("invalid LOOK effect binding")
    if direction not in ("forward", "left", "right", "back"):
        raise MineflayerAdapterProtocolError("invalid LOOK direction")
    return _encode_command(dict(type="effect", action_id=action_id, effect=LOOK_EFFECT, witness=witness,
                                **({"direction": direction} if direction != "forward" else {})))


def encode_menu(action_id, effect, witness, target):
    _require_probe_request_id(witness)
    if effect not in MENU_EFFECTS.values() or not witness.endswith(":before") or action_id != witness[:-7]+":"+effect or type(target) is not str or len(target)>220:
        raise MineflayerAdapterProtocolError("invalid menu binding")
    return _encode_command(dict(type="effect",action_id=action_id,effect=effect,witness=witness,target=target))


def encode_creation(action_id: str, effect: str, witness: str, target: str | None = None) -> str:
    _require_probe_request_id(witness)
    if (
        effect not in CREATION_EFFECT.values() or not witness.endswith(":before")
        or action_id != witness[:-7] + ":" + effect
    ):
        raise MineflayerAdapterProtocolError("invalid creation effect binding")
    command = dict(type="effect", action_id=action_id, effect=effect, witness=witness)
    if target is not None:
        from relay_v02.creation import INVENTORY_RECIPES, PLACE_PRODUCTS

        if type(target) is not str or (
            target not in INVENTORY_RECIPES if effect == CREATION_EFFECT["CRAFT"] else
            not re.fullmatch(r"[a-z0-9_.:/-]{1,128}@[1-9][0-9]{0,15}:-?[0-9]{1,9}:-?[0-9]{1,5}:-?[0-9]{1,9}(#[a-z0-9_]+)?", target)
            or "#" in target and target.rpartition("#")[2] not in PLACE_PRODUCTS
        ):
            raise MineflayerAdapterProtocolError("invalid creation target")
        command["target"] = target
    return _encode_command(command)


def encode_observe(
    request_id: str | None = None, *, settled_step: int | None = None, move: str = "off",
    destination: str | None = None, retreat_direction: tuple[float, float] | None = None,
) -> str:
    command: dict[str, object] = {"type": "observe"}
    if request_id is not None:
        _require_probe_request_id(request_id)
        command["request_id"] = request_id
    if settled_step is not None:
        if (
            move != OBSERVED_STEPS or request_id is None or not request_id.endswith(":next")
            or type(settled_step) is not int or not 0 < settled_step < 2**53
        ):
            raise MineflayerAdapterProtocolError("invalid settled step observation")
        command["settled_step"] = settled_step
    if destination is not None:
        if (
            settled_step is None
            or not (valid_destination_target(destination) or valid_frontier_target(destination))
            or subject_target(destination) is None and destination_anchor(destination) > settled_step
            or valid_frontier_target(destination) and int(destination.split(":", 2)[1]) != settled_step
        ):
            raise MineflayerAdapterProtocolError("invalid settled MOVE destination")
        command["destination"] = destination
    if retreat_direction is not None:
        if (
            move != OBSERVED_STEPS or request_id is None or not request_id.endswith(":before")
            or settled_step is not None or destination is not None
            or not isinstance(retreat_direction, tuple) or len(retreat_direction) != 2
            or not all(type(v) in (int, float) and math.isfinite(v) for v in retreat_direction)
            or not math.isclose(math.hypot(*retreat_direction), 1., abs_tol=1e-8)
        ):
            raise MineflayerAdapterProtocolError("invalid directional MOVE before observation")
        command["retreat_direction"] = list(retreat_direction)
    return _encode_command(command)


def encode_shutdown() -> str:
    return _encode_command({"type": "shutdown"})


def _encode_command(value: dict[str, object]) -> str:
    return json.dumps(
        value,
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
    ) + "\n"


def _decode_launch_config(value: object) -> MineflayerLaunchConfig:
    payload = _require_mapping("adapter config", value)
    _require_exact_keys(
        "adapter config",
        payload,
        {"host", "port", "username", "version"} | (payload.keys() & {"chat", "move", "life_view", "creation", "gather", "sleep", "release", "equipment", "look", "agro", "menu", "menu_extended", "auth"}),
    )
    if "auth" in payload and payload["auth"] not in ("offline", "microsoft"):
        raise MineflayerAdapterProtocolError("unexpected explicit authentication mode")
    if "move" in payload and payload["move"] not in _MOVE_MODES:
        raise MineflayerAdapterProtocolError("invalid MOVE startup mode")
    if "life_view" in payload and payload["life_view"] not in _LIFE_VIEWS:
        raise MineflayerAdapterProtocolError("invalid life view startup mode")
    version = payload["version"]
    if version is not None:
        version = _decoded_text("version", version)
    if "release" in payload and payload["release"] is not True:
        raise MineflayerAdapterProtocolError("invalid DROP capability")
    if "sleep" in payload and payload["sleep"] is not True:
        raise MineflayerAdapterProtocolError("invalid sleep capability")
    if "equipment" in payload and payload["equipment"] is not True:
        raise MineflayerAdapterProtocolError("invalid equipment capability")
    if "look" in payload and payload["look"] is not True:
        raise MineflayerAdapterProtocolError("invalid LOOK capability")
    if "menu_extended" in payload and payload["menu_extended"] is not True:
        raise MineflayerAdapterProtocolError("invalid extended menu config")
    if "menu" in payload and payload["menu"] is not True:
        raise MineflayerAdapterProtocolError("invalid menu config")
    if "agro" in payload and payload["agro"] is not True:
        raise MineflayerAdapterProtocolError("invalid agriculture capability")
    return MineflayerLaunchConfig(
        host=_decoded_text("host", payload["host"]),
        port=_decoded_port(payload["port"]),
        username=_decoded_text("username", payload["username"]),
        version=version,
        chat=payload.get("chat", "off"),
        move=payload.get("move", "off"),
        life_view=payload.get("life_view", "off"),
        creation=payload.get("creation", "off"),
        gather=payload.get("gather", "off"),
        sleep=payload.get("sleep", False),
        release=payload.get("release", False),
        equipment=payload.get("equipment", False),
        look=payload.get("look", False),
        agro=payload.get("agro", False),
        menu=payload.get("menu", False), menu_extended=payload.get("menu_extended", False),
        auth=payload.get("auth", "offline"),
    )


def _decode_snapshot(
    value: object, move: str, creation: str, gather: str,
    release: bool, equipment: bool, look: bool, agro: bool, menu: bool = False, menu_extended: bool = False,
) -> MineflayerSnapshot:
    payload = _require_mapping("snapshot", value)
    _require_exact_keys(
        "snapshot",
        payload,
        {
            "health",
            "food",
            "food_saturation",
            "oxygen_level",
            "position",
            "time",
            "inventory",
            "nearby_entities",
            "nearby_entities_coverage",
        } | (payload.keys() & {
            "readiness", "actor", "environment_features", "environment_cells", "observed_objects",
            "control_release", "effect_release", "retired_body",
            "defense_available", "defense_active", "defense_used",
            "display_names",
        })
        | ({"look_focus"} if look and "look_focus" in payload else set())
        | ({"water_state"} if move == OBSERVED_STEPS and "water_state" in payload else set())
        | ({"walk_qualification"} if move == OBSERVED_STEPS and "walk_qualification" in payload else set())
        | ({"walk_intents"} if move == OBSERVED_STEPS and "walk_intents" in payload else set())
        | (payload.keys() & {"reflex_input", "reflex_input_refusal"} if move == OBSERVED_STEPS else set())
        | ({"footing"} if move in _MOVE_MODES else set())
        | ({"destination_status"} if move == OBSERVED_STEPS and "destination_status" in payload else set())
        | ({"creation"} if creation != "off" else set())
        | ({"gather"} if "gather" in payload and gather != "off" else set())
        | ({"release"} if release else set()) | ({"equipment"} if equipment else set())
        | ({"agro"} if agro else set()) | ({"menu"} if menu else set()),
    )
    reflex_input = None
    if "reflex_input" in payload:
        direct = _require_mapping("reflex input", payload["reflex_input"])
        _require_exact_keys("reflex input", direct, {"source_seq", "control", "dx", "dz"})
        reflex_input = ReflexInput(**direct)
    raw_intents = payload.get("walk_intents", [])
    if type(raw_intents) is not list or len(raw_intents) > 4:
        raise MineflayerAdapterProtocolError("invalid MOVE intent directions")
    intents = []
    for entry in raw_intents:
        entry = _require_mapping("MOVE intent direction", entry)
        _require_exact_keys("MOVE intent direction", entry,
                            {"control", "dx", "dz", "status", "reason", "evidence"})
        intents.append(MoveIntentDirection(entry["control"], (entry["dx"], entry["dz"]),
                                           entry["status"], entry["reason"], entry["evidence"]))
    footing = None
    if payload.get("footing") is not None:
        step = _require_mapping("footing", payload["footing"])
        keys = {"source_seq", "dx", "dz", "issued"}
        if move == HOME_CORRIDOR:
            keys.add("leg")
            if step.get("leg") not in _CORRIDOR_LEGS:
                raise MineflayerAdapterProtocolError("unrecognized home corridor leg")
        walk = None
        if move == OBSERVED_STEPS and "walk" in step:
            keys.add("walk")
            binding = _require_mapping("walking binding", step["walk"])
            _require_exact_keys(
                "walking binding", binding,
                {"control", "observed"} | (binding.keys() & {"destination", "route_only", "approaches", "frontiers", "fixed_destinations"})
            )
            if "route_only" in binding and binding["route_only"] is not True:
                raise MineflayerAdapterProtocolError("route_only must be true or omitted")
            observed = binding["observed"]
            if observed is not None:
                observed = _require_mapping("walking observation", observed)
                _require_exact_keys("walking observation", observed, {"source", "kind"})
                observed = MineflayerWalkObservation(**observed)
            def decode_destination(value, *, tracked=False):
                anchor = _require_mapping("walking destination", value)
                _require_exact_keys("walking destination", anchor, {
                    "seq", "x", "y", "z", "source", "kind",
                } | (anchor.keys() & {"subject", "drop_height", "route_key"}))
                if "subject" in anchor:
                    subject = _require_mapping("walking subject", anchor["subject"])
                    _require_exact_keys("walking subject", subject, {"entity_id", "born_seq"})
                    anchor = {**anchor, "subject": ApproachSubject(**subject)}
                destination = WalkDestination(**anchor, tracked_identity=tracked)
                if destination.source == "look" and not look:
                    raise MineflayerAdapterProtocolError("MOVE destination outside authorized LOOK")
                return destination
            destination = decode_destination(binding["destination"]) if "destination" in binding else None
            approaches = binding.get("approaches", [])
            if not isinstance(approaches, list) or len(approaches) > 16:
                raise MineflayerAdapterProtocolError("invalid MOVE approaches")
            approaches = tuple(decode_destination(row, tracked=True) for row in approaches)
            fixed = binding.get("fixed_destinations", [])
            if type(fixed) is not list or len(fixed) > 8:
                raise MineflayerAdapterProtocolError("invalid MOVE fixed destinations")
            fixed = tuple(decode_destination(row) for row in fixed)
            frontiers = binding.get("frontiers", [])
            if type(frontiers) is not list or len(frontiers) > 4:
                raise MineflayerAdapterProtocolError("invalid MOVE frontiers")
            decoded = []
            for entry in frontiers:
                entry = _require_mapping("frontier direction", entry)
                _require_exact_keys("frontier direction", entry, {"control", "dx", "dz"})
                decoded.append(FrontierDirection(entry["control"], (entry["dx"], entry["dz"])))
            walk = MineflayerWalk(binding["control"], observed, destination,
                                  binding.get("route_only", False), approaches, tuple(decoded), "frontiers" in binding, fixed)
        _require_exact_keys("footing", step, keys)
        footing = MineflayerFooting(**{**step, "walk": walk})
    destination_status = None
    if "destination_status" in payload:
        terminal = _require_mapping("MOVE destination status", payload["destination_status"])
        _require_exact_keys(
            "MOVE destination status", terminal,
            {"target", "status"} | (terminal.keys() & {"subject", "cause", "next_walk", "collection"}),
        )
        if any(type(terminal[key]) is not str for key in ("cause", "next_walk") if key in terminal):
            raise MineflayerAdapterProtocolError("invalid MOVE destination diagnostics")
        if "subject" in terminal:
            subject = _require_mapping("MOVE destination subject", terminal["subject"])
            _require_exact_keys("MOVE destination subject", subject, {"entity_id", "born_seq", "x", "y", "z"})
            terminal = {**terminal, "subject": ApproachArrival(**subject)}
        if "collection" in terminal:
            collected = _require_mapping("MOVE item collection", terminal["collection"])
            _require_exact_keys("MOVE item collection", collected, {"entity_id", "born_seq", "item", "count"})
            terminal = {**terminal, "collection": ItemCollection(**collected)}
        destination_status = MineflayerDestinationStatus(**terminal)
    actor = None
    if "actor" in payload:
        binding = _require_mapping("actor", payload["actor"])
        _require_exact_keys("actor", binding, {"entity_id", "spawn_seq"})
        actor = MineflayerActor(**binding)
    control_release = None
    if "control_release" in payload:
        proof = _require_mapping("control release", payload["control_release"])
        _require_exact_keys("control release", proof, {"action_id", "actor"})
        binding = _require_mapping("control release actor", proof["actor"])
        _require_exact_keys("control release actor", binding, {"entity_id", "spawn_seq"})
        control_release = MineflayerControlRelease(proof["action_id"], MineflayerActor(**binding))
    effect_release = None
    if "effect_release" in payload:
        proof = _require_mapping("effect release", payload["effect_release"])
        _require_exact_keys("effect release", proof, {"action_id", "actor"})
        binding = _require_mapping("effect release actor", proof["actor"])
        _require_exact_keys("effect release actor", binding, {"entity_id", "spawn_seq"})
        effect_release = MineflayerEffectRelease(proof["action_id"], MineflayerActor(**binding))
    retired_body = None
    if "retired_body" in payload:
        proof = _require_mapping("retired body", payload["retired_body"])
        _require_exact_keys("retired body", proof, {"entity_id", "spawn_seq", "death_seq"})
        retired_body = MineflayerRetiredBody(**proof)
    ready = {"hand": False, "nearby": False}
    if "readiness" in payload:
        ready = _require_mapping("readiness", payload["readiness"])
        _require_exact_keys("readiness", ready, {"hand", "nearby"})
    position = _decode_position("position", payload["position"])
    time_value = payload["time"]
    time = None if time_value is None else _decode_time(time_value)
    inventory = tuple(
        _decode_inventory_item(item)
        for item in _require_list("inventory", payload["inventory"])
    )
    nearby_entities = tuple(
        _decode_entity_fact(entity)
        for entity in _require_list(
            "nearby_entities",
            payload["nearby_entities"],
        )
    )
    nearby_entities_coverage = _decode_nearby_entities_coverage(
        payload["nearby_entities_coverage"]
    )
    return MineflayerSnapshot(
        health=_decoded_non_negative_number("health", payload["health"]),
        food=_decoded_non_negative_number("food", payload["food"]),
        food_saturation=_decoded_non_negative_number(
            "food_saturation",
            payload["food_saturation"],
        ),
        oxygen_level=(
            None
            if payload["oxygen_level"] is None
            else _decoded_non_negative_number(
                "oxygen_level",
                payload["oxygen_level"],
            )
        ),
        position=position,
        water_state=_decode_water_state(payload["water_state"]) if "water_state" in payload else None,
        time=time,
        inventory=inventory,
        nearby_entities=nearby_entities,
        nearby_entities_coverage=nearby_entities_coverage,
        actor=actor,
        control_release=control_release, effect_release=effect_release, retired_body=retired_body,
        defense_supported="defense_available" in payload,
        defense_available=payload.get("defense_available"), defense_active=payload.get("defense_active"),
        defense_used=payload.get("defense_used"),
        footing=footing,
        walk_qualification=payload.get("walk_qualification"),
        walk_intents=tuple(intents),
        reflex_input=reflex_input, reflex_input_refusal=payload.get("reflex_input_refusal"),
        destination_status=destination_status,
        hand_ready=ready["hand"],
        nearby_ready=ready["nearby"],
        environment_features=_decode_environment_features(payload.get("environment_features")),
        environment_cells=_decode_environment_cells(payload.get("environment_cells")),
        observed_objects=_decode_observed_objects(payload.get("observed_objects"), look),
        display_names=_decode_display_names(payload.get("display_names", [])),
        creation=_decode_creation(payload.get("creation"), creation),
        equipment=_decode_equipment(payload.get("equipment")),
        gather=_decode_gather(payload.get("gather"), gather),
        release=_decode_drop(payload.get("release")),
        agro=_decode_agro(payload.get("agro")),
        menu=decode_menu(payload.get("menu"), extended=menu_extended),
        look_focus=_decode_look_focus(payload["look_focus"], position) if "look_focus" in payload else None,
    )


def _decode_look_focus(value, position):
    row = _require_mapping("LOOK view", value)
    _require_exact_keys("LOOK view", row, {"level", "epoch", "yaw"} | (row.keys() & {"sample", "directional"}))
    witness, rows, surface, terrain, direction = None, [], None, [], "forward"
    if "sample" in row:
        sample = _require_mapping("LOOK sample", row["sample"])
        _require_exact_keys("LOOK sample", sample, {"witness", "entities"} | (sample.keys() & {"front_surface", "terrain", "direction"}))
        direction = sample.get("direction", "forward")
        if "terrain" in sample:
            terrain_rows = _require_list("LOOK terrain", sample["terrain"])
            if not 1 <= len(terrain_rows) <= LOOK_TERRAIN_LIMIT:
                raise MineflayerAdapterProtocolError("LOOK terrain exceeds observation bound or is empty")
            for value in terrain_rows:
                record = _require_mapping("LOOK terrain cell", value)
                _require_exact_keys("LOOK terrain cell", record, {"kind", "x", "y", "z", "block"})
                terrain.append(LookTerrain(**record))
        if "front_surface" in sample:
            record = _require_mapping("LOOK surface", sample["front_surface"])
            _require_exact_keys("LOOK surface", record, {"block", "x", "y", "z", "distance"})
            surface = LookSurface(record["block"], record["x"], record["y"], record["z"], record["distance"])
        witness = _decoded_text("LOOK witness", sample["witness"])
        entities = _require_list("LOOK entities", sample["entities"])
        if len(entities) > LOOK_ENTITY_LIMIT:
            raise MineflayerAdapterProtocolError("LOOK sample exceeds observation bound")
        for value in entities:
            record = _require_mapping("LOOK entity", value)
            _require_exact_keys("LOOK entity", record, {"id", "kind", "born_seq", "x", "y", "z"})
            rows.append(LookEntity(record["id"], record["born_seq"], record["kind"],
                                   (record["x"], record["y"], record["z"])))
    return LookView(row["level"], row["epoch"], row["yaw"], (position.x, position.y, position.z),
                    witness, tuple(rows), surface, tuple(terrain), row.get("directional", False), direction)


def _decode_agro(value, *, nested=False):
    if value is None:
        return None
    row = dict(_require_mapping("agriculture", value))
    _require_exact_keys("agriculture", row, {"level", "epoch", "seeds", "wheat", "sow", "harvest", "readback"} | (row.keys() & {"crop", "till", "prepare", "tool", "alternatives"}))
    try:
        def hand_plan(raw):
            plan = dict(_require_mapping("hand transfer", raw))
            _require_exact_keys("hand transfer", plan, {"cell", "source", "hand", "item", "count", "carried", "carried_count"} | (plan.keys() & {"generic", "damage", "carried_damage"}))
            plan["cell"] = tuple(_require_list("hand cell", plan["cell"]))
            return HandTransfer(**plan)
        if row.get("tool") is not None:
            row["tool"] = tuple(_require_list("till tool", row["tool"]))
        if row.get("prepare") is not None:
            row["prepare"] = hand_plan(row["prepare"])
        for key in ("sow", "harvest", "till"):
            if key not in row:
                continue
            if row[key] is not None:
                row[key] = tuple(_require_list("agriculture cell", row[key]))
        if row["readback"] is not None:
            proof = dict(_require_mapping("agriculture proof", row["readback"]))
            _require_exact_keys("agriculture proof", proof, {"witness", "effect", "cell"} | (proof.keys() & {"crop", "transfer", "tool"}))
            if proof.get("tool") is not None:
                proof["tool"] = tuple(_require_list("till proof tool", proof["tool"]))
            if proof.get("transfer") is not None:
                proof["transfer"] = hand_plan(proof["transfer"])
            proof["cell"] = tuple(_require_list("agriculture effect cell", proof["cell"]))
            row["readback"] = AgroProof(**proof)
        if "alternatives" in row:
            if nested:
                raise ValueError("nested agriculture alternatives")
            row["alternatives"] = tuple(_decode_agro(raw, nested=True)
                                        for raw in _require_list("agriculture alternatives", row["alternatives"]))
        return AgroView(**row)
    except (TypeError, ValueError) as exc:
        raise MineflayerAdapterProtocolError("invalid agriculture observation") from exc


def _decode_drop(value):
    if value is None:
        return None
    row = _require_mapping("DROP view", value)
    _require_exact_keys("DROP view", row, {"level", "epoch", "slot", "readback"} | (row.keys() & {"offers"}))
    proof = row["readback"]
    try:
        if proof is not None:
            proof = _require_mapping("DROP readback", proof)
            _require_exact_keys("DROP readback", proof, {"witness", "slot", "entity_id", "born_seq"} | (proof.keys() & {"item", "count"}))
            proof = DropReadback(**proof)
        return DropView(row["level"], row["epoch"], row["slot"], proof, tuple(row["offers"]) if "offers" in row else None)
    except (ValueError, TypeError) as exc:
        raise MineflayerAdapterProtocolError("invalid DROP observation") from exc


def _decode_equipment(value):
    if value is None:
        return None
    fields = _require_mapping("equipment", value)
    _require_exact_keys("equipment", fields, {"slots", "proof"})
    try:
        return EquipmentView(tuple(_require_list("gear slots", fields["slots"])), fields["proof"])
    except ValueError as exc:
        raise MineflayerAdapterProtocolError("invalid equipment evidence") from exc


def _decode_creation(value: object, mode: str) -> CreationView | None:
    if value is None:
        return None
    fields = _require_mapping("creation", value)
    _require_exact_keys("creation", fields, {"craft_ready", "site", "readback"} | (fields.keys() & {"recipe", "recipes", "sites"}))
    _require_bool("craft readiness", fields["craft_ready"])

    def parse_cell(raw):
        if raw is None:
            return None
        cell = _require_mapping("placement", raw)
        _require_exact_keys("placement", cell, {"level", "epoch", "x", "y", "z"} | ({"material"} if "material" in cell else set()))
        return PlaceCell(**cell)

    try:
        site = parse_cell(fields["site"])
        recipes = tuple(_require_list("creation recipes", fields["recipes"])) if "recipes" in fields else None
        sites = tuple(parse_cell(cell) for cell in _require_list("creation sites", fields["sites"])) if "sites" in fields else None
        if (recipes is None) != (sites is None):
            raise ValueError("incomplete creation offers")
        proof = None
        if fields["readback"] is not None:
            row = dict(_require_mapping("creation readback", fields["readback"]))
            _require_exact_keys("creation readback", row, {"witness", "effect", "logs", "planks", "cell"} | (row.keys() & {"recipe", "quantities"}))
            if "quantities" in row:
                row["quantities"] = tuple(_require_list("creation quantities", row["quantities"]))
            row["cell"] = parse_cell(row["cell"])
            proof = CreateReadback(**row)
        enabled = CREATION_MODES[mode]
        if (
            fields["craft_ready"] and "CRAFT" not in enabled
            or (site or sites) and "PLACE" not in enabled
            or proof and proof.effect not in {CREATION_EFFECT[k] for k in enabled}
        ):
            raise ValueError("unadvertised creation evidence")
        return CreationView(fields["craft_ready"], site, proof, fields.get("recipe"), recipes, sites)
    except (ValueError, TypeError) as exc:
        raise MineflayerAdapterProtocolError("invalid creation evidence") from exc


def _decode_gather(raw, mode):
    if raw is None:
        return None
    fields = _require_mapping("gather", raw)
    _require_exact_keys("gather", fields, {"witness", "level", "epoch", "removed", "collected"})
    mark, level, epoch, cell = (fields[k] for k in ("witness", "level", "epoch", "removed"))
    _require_probe_request_id(mark)
    rows = _require_list("collected", fields["collected"])
    try:
        if (not isinstance(level, str) or re.fullmatch(r"[a-z0-9_./:-]{1,128}", level) is None
            or type(epoch) is not int or not 0 < epoch < 2**53
            or len(rows) > MINEFLAYER_NEARBY_ENTITY_MAX_ENTITIES or (mode == "dig" and rows)
            or (cell is None and not rows) or (cell is not None and mode == "acquire")):
            raise ValueError
        if cell is not None:
            _require_dig_cell(cell)
            cell = tuple(cell)
        collected = tuple(Collection(**row) for row in rows)
        if len({row.entity_id for row in collected}) != len(collected):
            raise ValueError
    except (TypeError, ValueError) as exc:
        raise MineflayerAdapterProtocolError("invalid gather observation") from exc
    return GatherObservation(mark, level, epoch, cell, collected)


def _decode_display_names(value):
    try:
        rows = tuple(DisplayName(**row) for row in _require_list("display_names", value))
        if valid_display_names(rows):
            return rows
    except (ValueError, TypeError):
        pass
    raise MineflayerAdapterProtocolError("invalid public display names")


def _decode_observed_objects(value: object, look: bool) -> ObservedObjects | None:
    if value is None:
        return None
    fields = _require_mapping("observed objects", value)
    keys = {"level", "epoch", "blocks", "drops"}
    optional = ({"gaze"} if look and "gaze" in fields else set())
    if "adjacent_walls" in fields:
        optional.add("adjacent_walls")
    if "dig_grants" in fields:
        optional.add("dig_grants")
    if "dig_denials" in fields:
        optional.add("dig_denials")
    _require_exact_keys("observed objects", fields, keys | optional)
    blocks = _require_list("object blocks", fields["blocks"])
    drops = _require_list("object drops", fields["drops"])
    walls = _require_list("adjacent walls", fields.get("adjacent_walls", []))
    if len(blocks) > 3 or len(drops) > MINEFLAYER_NEARBY_ENTITY_MAX_ENTITIES or len(walls) > 8:
        raise MineflayerAdapterProtocolError("too many object observations")
    for row in (*blocks, *walls):
        _require_exact_keys("object block", _require_mapping("object block", row),
                            {"x", "y", "z", "block"})
    for row in drops:
        _require_exact_keys("object drop", _require_mapping("object drop", row),
                            {"entity_id", "born_seq", "item"})
    gaze = None
    if "gaze" in fields:
        raw = _require_mapping("gaze", fields["gaze"])
        _require_exact_keys("gaze", raw, {"bearing", "block"})
        aimed = _require_mapping("gaze block", raw["block"])
        _require_exact_keys("gaze block", aimed, {"x", "y", "z", "block"})
        gaze = ObservedGaze(raw["bearing"], ObservedBlock(**aimed))
    grants = None
    if "dig_grants" in fields:
        raw_grants = _require_list("dig grants", fields["dig_grants"])
        grants = []
        for raw in raw_grants:
            item = _require_mapping("dig grant", raw)
            _require_exact_keys("dig grant", item, {"x", "y", "z", "block", "signature"})
            signature = _require_list("dig signature", item["signature"])
            grants.append((ObservedBlock(**{k: item[k] for k in ("x", "y", "z", "block")}), tuple(signature)))
        grants = tuple(grants)
    denials = _require_list("dig denials", fields.get("dig_denials", []))
    for raw in denials:
        _require_exact_keys("dig denial", _require_mapping("dig denial", raw), {"x", "y", "z", "block"})
    return ObservedObjects(
        fields["level"], fields["epoch"], tuple(ObservedBlock(**row) for row in blocks),
        tuple(ObservedDrop(**row) for row in drops), gaze,
        tuple(ObservedBlock(**row) for row in walls), grants, tuple(ObservedBlock(**row) for row in denials),
    )


def _decode_environment_cells(value: object) -> tuple[EnvironmentCell, ...]:
    if value is None:
        return ()
    rows = _require_list("environment cells", value)
    if len(rows) > 2:
        raise MineflayerAdapterProtocolError("too many environment cells")
    cells = []
    for row in rows:
        fields = _require_mapping("environment cell", row)
        _require_exact_keys("environment cell", fields, {"level", "epoch", "x", "y", "z", "kind"})
        cells.append(EnvironmentCell(**fields))
    return tuple(cells)


def _decode_environment_features(value: object) -> tuple[EnvironmentFeature, ...] | None:
    if value is None:
        return None
    rows = _require_list("environment features", value)
    if len(rows) > MAX_ENVIRONMENT_FEATURES:
        raise MineflayerAdapterProtocolError("too many environment features")
    features = []
    for row in rows:
        fields = _require_mapping("environment feature", row)
        _require_exact_keys("environment feature", fields, {"kind", "bearing", "distance"})
        features.append(EnvironmentFeature(**fields))
    return tuple(features)


def _decode_position(name: str, value: object) -> MineflayerPosition:
    payload = _require_mapping(name, value)
    _require_exact_keys(name, payload, {"x", "y", "z"})
    return MineflayerPosition(
        x=_decoded_number(f"{name}.x", payload["x"]),
        y=_decoded_number(f"{name}.y", payload["y"]),
        z=_decoded_number(f"{name}.z", payload["z"]),
    )


def _decode_time(value: object) -> MineflayerTime:
    payload = _require_mapping("time", value)
    _require_exact_keys(
        "time",
        payload,
        {"time_of_day", "day", "is_day"},
    )
    return MineflayerTime(
        time_of_day=_decoded_non_negative_int(
            "time_of_day",
            payload["time_of_day"],
        ),
        day=_decoded_non_negative_int("day", payload["day"]),
        is_day=_decoded_bool("is_day", payload["is_day"]),
    )


def _decode_inventory_item(value: object) -> MineflayerInventoryItem:
    payload = _require_mapping("inventory item", value)
    _require_exact_keys(
        "inventory item",
        payload,
        {"name", "count", "slot"},
    )
    return MineflayerInventoryItem(
        name=_decoded_text("inventory item name", payload["name"]),
        count=_decoded_non_negative_int(
            "inventory item count",
            payload["count"],
        ),
        slot=_decoded_non_negative_int("inventory item slot", payload["slot"]),
    )


def _decode_nearby_entities_coverage(
    value: object,
) -> MineflayerNearbyEntitiesCoverage:
    payload = _require_mapping("nearby_entities_coverage", value)
    _require_exact_keys(
        "nearby_entities_coverage",
        payload,
        {
            "source_scope",
            "max_distance",
            "max_entities",
            "candidate_count",
            "truncated",
        },
    )
    return MineflayerNearbyEntitiesCoverage(
        source_scope=_decoded_text(
            "nearby entity source_scope",
            payload["source_scope"],
        ),
        max_distance=_decoded_non_negative_number(
            "nearby entity max_distance",
            payload["max_distance"],
        ),
        max_entities=_decoded_non_negative_int(
            "nearby entity max_entities",
            payload["max_entities"],
        ),
        candidate_count=_decoded_non_negative_int(
            "nearby entity candidate_count",
            payload["candidate_count"],
        ),
        truncated=_decoded_bool(
            "nearby entity truncated",
            payload["truncated"],
        ),
    )


def _decode_entity_fact(value: object) -> MineflayerEntityFact:
    payload = _require_mapping("nearby entity", value)
    _require_exact_keys(
        "nearby entity",
        payload,
        {"id", "name", "type", "distance", "position"} | (payload.keys() & {"protected", "born_seq"}),
    )
    name = payload["name"]
    if name is not None:
        name = _decoded_text("entity name", name)
    entity_type = payload["type"]
    if entity_type is not None:
        entity_type = _decoded_text("entity type", entity_type)
    return MineflayerEntityFact(
        entity_id=_decoded_non_negative_int("entity id", payload["id"]),
        name=name,
        entity_type=entity_type,
        protected=payload.get("protected", False),
        born_seq=payload.get("born_seq"),
        distance=_decoded_non_negative_number(
            "entity distance",
            payload["distance"],
        ),
        position=_decode_position("entity position", payload["position"]),
    )


def _require_mapping(name: str, value: object) -> dict[str, Any]:
    if not isinstance(value, dict):
        raise MineflayerAdapterProtocolError(f"{name} must be an object")
    return value


def _require_list(name: str, value: object) -> list[Any]:
    if not isinstance(value, list):
        raise MineflayerAdapterProtocolError(f"{name} must be an array")
    return value


def _require_exact_keys(
    name: str,
    value: dict[str, Any],
    expected: set[str],
) -> None:
    actual = set(value)
    if actual != expected:
        raise MineflayerAdapterProtocolError(
            f"{name} fields are invalid; "
            f"missing={sorted(expected - actual)}, "
            f"unexpected={sorted(actual - expected)}"
        )


def _require_text(name: str, value: object) -> None:
    if not isinstance(value, str) or not value.strip():
        raise MineflayerAdapterProtocolError(
            f"{name} must be a non-empty string"
        )


def _decoded_text(name: str, value: object) -> str:
    _require_text(name, value)
    return value


def _require_seq(value: object) -> None:
    if not isinstance(value, int) or isinstance(value, bool) or value < 0:
        raise MineflayerAdapterProtocolError(
            "seq must be a non-negative integer"
        )


def _decoded_seq(value: object) -> int:
    _require_seq(value)
    return value


def _require_port(value: object) -> None:
    if (
        not isinstance(value, int)
        or isinstance(value, bool)
        or value < 1
        or value > 65535
    ):
        raise MineflayerAdapterProtocolError(
            "port must be an integer in 1..65535"
        )


def _decoded_port(value: object) -> int:
    _require_port(value)
    return value


def _require_bool(name: str, value: object) -> None:
    if not isinstance(value, bool):
        raise MineflayerAdapterProtocolError(f"{name} must be boolean")


def _decoded_bool(name: str, value: object) -> bool:
    _require_bool(name, value)
    return value


def _require_non_negative_int(name: str, value: object) -> None:
    if not isinstance(value, int) or isinstance(value, bool) or value < 0:
        raise MineflayerAdapterProtocolError(
            f"{name} must be a non-negative integer"
        )


def _decoded_non_negative_int(name: str, value: object) -> int:
    _require_non_negative_int(name, value)
    return value


def _require_number(name: str, value: object) -> None:
    if (
        not isinstance(value, (int, float))
        or isinstance(value, bool)
        or not math.isfinite(value)
    ):
        raise MineflayerAdapterProtocolError(
            f"{name} must be a finite number"
        )


def _decoded_number(name: str, value: object) -> float:
    _require_number(name, value)
    return float(value)


def _require_non_negative_number(name: str, value: object) -> None:
    _require_number(name, value)
    if value < 0:
        raise MineflayerAdapterProtocolError(
            f"{name} must be non-negative"
        )


def _decoded_non_negative_number(name: str, value: object) -> float:
    _require_non_negative_number(name, value)
    return float(value)
