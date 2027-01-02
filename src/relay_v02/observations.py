"""Bounds and names for the current v0.2 observation projection."""

import re
from dataclasses import dataclass

from .agro import AGRO_OPERATIONS
from .classification_profiles import minecraft_materials_profile
from .menu import MENU_OPERATIONS

_SEED_PLANTS = frozenset(minecraft_materials_profile()["seed_plants"])

_ENTITY_KIND = re.compile(r"[a-z][a-z0-9_]{0,47}")


def observed_entity_kind(kind):
    """One concrete registry kind, not a player name or an unknown placeholder."""
    return (
        type(kind) is str and _ENTITY_KIND.fullmatch(kind) is not None
        and kind not in {"unknown", "entity", "player"}
    )

def observed_block_name(name):
    """A positive concrete non-air registry identifier, not an invented block."""
    return observed_entity_kind(name) and name not in {"air", "cave_air", "void_air"}


_FEATURE_KINDS = frozenset({"water", "height_change", "chest", "tree_part", "flower"})
_FEATURE_BEARINGS = frozenset({"front", "left", "right"})
MAX_ENVIRONMENT_FEATURES = 3


@dataclass(frozen=True)
class EnvironmentFeature:
    # An observed local feature, not a body operation or map coordinates.

    kind: str
    bearing: str
    distance: int


@dataclass(frozen=True)
class EnvironmentCell:
    # Optional local sight witness, never a Target or route grant.
    level: str
    epoch: int
    x: int
    y: int
    z: int
    kind: str

    @property
    def key(self):
        return self.level, self.epoch, self.x, self.y, self.z


@dataclass(frozen=True)
class EnvironmentChange:
    before_sequence: int
    before: str
    after: EnvironmentCell


_LEVEL = re.compile(r"[a-z0-9_.:/-]{1,128}")


@dataclass(frozen=True)
class ObservedBlock:
    x: int
    y: int
    z: int
    block: str

    @property
    def kind(self):
        if self.block.endswith("_log"):
            return "trunk"
        if self.block in _SEED_PLANTS:
            return "seed_plant"
        if self.block in ("chest", "trapped_chest"):
            return "chest"
        return "block:" + self.block

    @property
    def key(self):
        # References a cell and the observed block kind, not a whole tree identity.
        return self.x, self.y, self.z, self.block


@dataclass(frozen=True)
class InspectionAnchor:
    # Fixed from an accepted local block and an existing Body-owned step.
    target: str
    level_scope: tuple[str, int]
    body_epoch: int
    block: ObservedBlock


@dataclass(frozen=True)
class ObservedDrop:
    entity_id: int
    born_seq: int
    item: str | None

    @property
    def key(self):
        return self.entity_id, self.born_seq

    @property
    def item_status(self):
        return "UNKNOWN" if self.item is None else "OBSERVED"


@dataclass(frozen=True)
class ObservedGaze:
    bearing: str
    block: ObservedBlock


@dataclass(frozen=True)
class ObservedObjects:
    # Outer Frame supplies the Self/session, observed sequence and time.
    level: str
    epoch: int
    blocks: tuple[ObservedBlock, ...]
    drops: tuple[ObservedDrop, ...]
    gaze: ObservedGaze | None = None
    # A separate bounded close contact survey, not the ordinary gaze quota.
    adjacent_walls: tuple[ObservedBlock, ...] = ()
    # None denotes legacy snapshot format, not a new observation.
    dig_grants: tuple[tuple[ObservedBlock, tuple[int, int, float]], ...] | None = None
    dig_denials: tuple[ObservedBlock, ...] = ()

    @property
    def scope(self):
        return self.level, self.epoch

    @property
    def current_blocks(self):
        """Positive current block facts, retaining exact cell identity."""
        return tuple(dict.fromkeys((*self.blocks, *self.adjacent_walls)))


def valid_observed_objects(value, sequence=None):
    if value is None:
        return True
    if (
        type(value) is not ObservedObjects
        or type(value.level) is not str or _LEVEL.fullmatch(value.level) is None
        or type(value.epoch) is not int or not 1 <= value.epoch < 2**53
        or type(value.blocks) is not tuple or len(value.blocks) > 3
        or type(value.drops) is not tuple or len(value.drops) > LIMITS["NearbyCount"]
        or type(value.adjacent_walls) is not tuple or len(value.adjacent_walls) > 8
        or not (value.blocks or value.drops or value.adjacent_walls)
    ):
        return False
    return (
        all(
            type(row) is ObservedBlock and observed_block_name(row.block)
            and all(type(n) is int and valid_value(axis, n) for axis, n in (
                ("PositionX", row.x), ("PositionY", row.y), ("PositionZ", row.z),
            ))
            for row in (*value.blocks, *value.adjacent_walls)
        )
        and len({row.block for row in value.blocks}) == len(value.blocks)
        and len({row.key[:3] for row in value.blocks}) == len(value.blocks)
        and len({row.key[:3] for row in value.adjacent_walls}) == len(value.adjacent_walls)
        # The same current cell may occur in both observations, but may not
        # report two different block identities.
        and len({row.key[:3] for row in value.current_blocks}) == len(value.current_blocks)
        and (value.dig_grants is None or (
            type(value.dig_grants) is tuple and len(value.dig_grants) <= 11
            and all(type(grant) is tuple and len(grant) == 2 and grant[0] in value.current_blocks
                    and type(grant[1]) is tuple and len(grant[1]) == 3
                    and all(type(n) in (int, float) for n in grant[1])
                    and type(grant[1][0]) is int and 0 <= grant[1][0] < 2**53
                    and type(grant[1][1]) is int and -1 <= grant[1][1] < 2**53
                    and 0 <= grant[1][2] <= 6000 for grant in value.dig_grants)
            and len({grant[0] for grant in value.dig_grants}) == len(value.dig_grants)
        ))
        and type(value.dig_denials) is tuple and len(value.dig_denials) <= 11
        and all(type(block) is ObservedBlock and block in value.current_blocks
                and block not in dict(value.dig_grants or ()) for block in value.dig_denials)
        and len(set(value.dig_denials)) == len(value.dig_denials)
        and (value.gaze is None or (
            type(value.gaze) is ObservedGaze
            and type(value.gaze.bearing) is str and value.gaze.bearing in ("front", "lower")
            and type(value.gaze.block) is ObservedBlock
            and all(type(n) is int for n in value.gaze.block.key[:3])
            and type(value.gaze.block.block) is str and value.gaze.block in value.blocks
        ))
        and all(
            type(row) is ObservedDrop and type(row.entity_id) is int
            and 0 <= row.entity_id <= LIMITS["HostileEntity"]
            and type(row.born_seq) is int and 0 < row.born_seq < 2**53
            and (sequence is None or row.born_seq <= sequence)
            and (row.item is None or observed_entity_kind(row.item))
            for row in value.drops
        )
        and len({row.entity_id for row in value.drops}) == len(value.drops)
    )


def valid_environment_cell(value):
    return value is None or (
        type(value) is EnvironmentCell
        and type(value.level) is str and _LEVEL.fullmatch(value.level) is not None
        and type(value.epoch) is int and 1 <= value.epoch <= 2**53 - 1
        and type(value.kind) is str and value.kind in ("flower", "air")
        and all(valid_value(name, number) and number is not None for name, number in (
            ("PositionX", value.x), ("PositionY", value.y), ("PositionZ", value.z),
        ))
    )


def valid_environment_cells(rows):
    return (
        type(rows) is tuple and len(rows) <= 2
        and all(row is not None and valid_environment_cell(row) for row in rows)
        and len({row.kind for row in rows}) == len(rows)
        and (len(rows) != 2 or (
            rows[0].key[:2] == rows[1].key[:2] and rows[0].key != rows[1].key
        ))
    )


def valid_environment_features(value):
    if value is None:
        return True
    if type(value) is not tuple or len(value) > MAX_ENVIRONMENT_FEATURES:
        return False
    return all(
        type(row) is EnvironmentFeature
        and type(row.kind) is str and row.kind in _FEATURE_KINDS
        and type(row.bearing) is str and row.bearing in _FEATURE_BEARINGS
        and type(row.distance) is int and 1 <= row.distance <= 5
        for row in value
    ) and len({row.kind for row in value}) == len(value)


# Local escape qualification evidence, never itself movement authority.
WATER_ESCAPE_STATUS = {"CLEAR": 1, "UNKNOWN": 2, "STANCE": 3, "UNQUALIFIED": 4,
                       "OBSTRUCTED": 5, "BOUNDED": 6, "INAPPLICABLE": 7}

WATER_RETURN_STATUS = {"NONE": 1, "QUALIFIED": 2, "BLOCKED": 3, "UNKNOWN": 4}

LIMITS = {
    "InterfaceReady": 1,  # Positively connected nonphysical Body interface.
    "BodyHealth": 20,
    "BodyOxygen": 20,
    "BodySubmerged": 1,
    "BodyInWater": 1,
    "WaterGrounded": 1,
    "WaterEscape": 2,
    "WaterEscapeStatus": 7,
    "WaterReturnStatus": 4,
    "WaterReturnDistance": 128,
    "MenuOffer": 1,
    "MenuProof": 1,
    "MenuState": 2**31 - 1,
    "MenuOwned": 1,
    "MenuStock": 36 * 64,
    "BodyHunger": 20,
    "ReturnMargin": 20,
    "HandReady": 1,
    "NearbyReady": 1,
    "Resting": 1,
    "Sleeping": 1,
    "SleepSafe": 1,  # Internal, current native sleep readiness; not L1 context.
    "BedX": 29_999_980,
    "BedY": 2_048,
    "BedZ": 29_999_980,
    "HostileEntity": 2**31 - 1,
    "HostileInReach": 1,
    "HostileSeenSince": 2**63 - 1,
    # Runtime-only native block cells, never targets or prompt fields.
    "PositionX": 30_000_000,
    "PositionY": 2_048,
    "PositionZ": 30_000_000,
    "NearbyCount": 16,
    "Inventory": 36 * 64,
    "Stationary": 1,
    "BodyBusy": 1,
    "Threat": 1,
    "AtShelter": 1,
    "Daylight": 1,
    "BedReachable": 1,
    "StepTarget": 2**53 - 1,
    "StepOpen": 1,
    "StepBack": 1,
    "AtStep": 1,
    "CraftReady": 1,
    "PlaceCell": 1,
    "DropPressure": 1,
    "DropOffer": 64,
    "DroppedOffer": 64,
    "DropDirtSlot": 35,
    "DroppedDirtSlot": 35,
}

# A required projection key may still have an UNKNOWN value. Optionals have no
# key until Perception has received the first frame for that fact.
REQUIRED = {
    "hunger": ("BodyHunger", "self"),
    "health": ("BodyHealth", "self"),
    "bread": ("Inventory", "bread"),
    "stationary": ("Stationary", "self"),
}
OPTIONAL = {
    "apple": ("Inventory", "apple"),
    "return_margin": ("ReturnMargin", "self"),
    "threat": ("Threat", "self"),
    "hand_ready": ("HandReady", "self"),
    "nearby_ready": ("NearbyReady", "self"),
    "resting": ("Resting", "self"),
    "sleeping": ("Sleeping", "self"),
    "bed_x": ("BedX", "self"),
    "bed_y": ("BedY", "self"),
    "bed_z": ("BedZ", "self"),
    "hostile_id": ("HostileEntity", "self"),
    "hostile_reach": ("HostileInReach", "self"),
    "hostile_since": ("HostileSeenSince", "self"),
    "step_target": ("StepTarget", "self"),
    "step_open": ("StepOpen", "self"),
    "at_step": ("AtStep", "self"),
    "daylight": ("Daylight", "self"),
    "bed_reachable": ("BedReachable", "self"),
    "oak_log": ("Inventory", "oak_log"),
    "oak_planks": ("Inventory", "oak_planks"),
    "craft_ready": ("CraftReady", "self"),
    "drop_dirt_slot": ("DropDirtSlot", "self"),
}


def operation_ready(operation, hand, nearby):
    """Availability only: a binding, authorization and dispatch checks are still required."""
    return (operation not in ("EAT", "ATTACK", "CRAFT", "PLACE", "DIG", "ACQUIRE", "SLEEP", "DROP", "USE", "UNUSE", *AGRO_OPERATIONS) or hand is True) and (
        operation not in ("MOVE", "SWIM", "REST", "ATTACK", "PLACE", "DIG", "ACQUIRE", "SLEEP", "DROP", *AGRO_OPERATIONS, *MENU_OPERATIONS) or nearby is True
    )


def valid_value(kind, value):
    if kind in ("PositionX", "PositionY", "PositionZ", "BedX", "BedY", "BedZ") and type(value) is int:
        return abs(value) <= LIMITS[kind]
    return kind in LIMITS and (value is None or type(value) is int and 0 <= value <= LIMITS[kind])
