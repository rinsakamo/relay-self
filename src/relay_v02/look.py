"""One positive-only directional Perception sample from the current body."""

import math
import re
from dataclasses import dataclass

from .observations import observed_block_name, observed_entity_kind

LOOK_GOAL = "exploration:LOOK:self"
LOOK_REASON = "OBSERVED_FOCUS"
LOOK_ENTITY_LIMIT = 16
LOOK_TERRAIN_LIMIT = 6
LOOK_DIRECTIONS = ("forward", "left", "right", "back")
_OFFSETS = dict(zip(LOOK_DIRECTIONS, (0, math.pi/2, -math.pi/2, math.pi), strict=True))
_CHESTS = frozenset({"chest", "trapped_chest"})
_AIR = frozenset({"air", "cave_air"})
_FLOWERS = frozenset({
    "dandelion", "poppy", "blue_orchid", "allium", "azure_bluet", "oxeye_daisy",
    "cornflower", "lily_of_the_valley", "red_tulip", "orange_tulip", "white_tulip", "pink_tulip",
})
_WORLD = re.compile(r"[a-z0-9_.:/-]{1,128}")
_BLOCK = re.compile(r"[a-z][a-z0-9_]{0,63}")
_WITNESS = re.compile(r"[A-Za-z0-9][A-Za-z0-9._:-]{0,120}:before")
_MAX_AXIS = (30_000_000, 2_048, 30_000_000)
_COS_30 = math.sqrt(3) / 2


@dataclass(frozen=True)
class LookEntity:
    entity_id: int
    born_seq: int
    kind: str
    position: tuple[float, float, float]


@dataclass(frozen=True)
class LookSurface:
    block: str
    x: int
    y: int
    z: int
    distance: int


@dataclass(frozen=True)
class LookTerrain:
    kind: str
    x: int
    y: int
    z: int
    block: str

    @property
    def cell(self):
        return self.x, self.y, self.z


@dataclass(frozen=True)
class LookView:
    level: str
    epoch: int
    yaw: float
    origin: tuple[float, float, float]
    witness: str | None = None
    entities: tuple[LookEntity, ...] = ()
    front_surface: LookSurface | None = None
    terrain: tuple[LookTerrain, ...] = ()
    directional: bool = False
    direction: str = "forward"

    @property
    def scope(self):
        return self.level, self.epoch

    @property
    def pose(self):
        return self.level, self.epoch, self.yaw, self.origin

    @property
    def sample_yaw(self):
        return self.yaw + _OFFSETS[self.direction]

    def target_for(self, direction):
        # One ordinary opportunity per occupied cell and coarse facing; native
        # evidence still binds the exact pose and loaded world, not this label.
        x, y, z = map(math.floor, self.origin)
        heading = (math.floor(self.yaw * 24 / math.tau + 0.5) + {"forward": 0, "left": 6, "right": -6, "back": 12}[direction]) % 24
        return f"look:{self.epoch}:{x}:{y}:{z}:{heading}"

    @property
    def target(self):
        return self.target_for(self.direction)

    @property
    def targets(self):
        return tuple(self.target_for(d) for d in (LOOK_DIRECTIONS if self.directional else ("forward",)))

    def direction_for(self, target):
        return next((d for d in LOOK_DIRECTIONS if self.target_for(d) == target and target in self.targets), None)


@dataclass(frozen=True)
class LookInterest:
    scope: tuple[str, int]
    sequence: int
    subject: LookEntity | LookTerrain
    origin: tuple[float, float, float] | None = None

    def view(self):
        subject = self.subject
        fact = {"kind": subject.kind}
        if isinstance(subject, LookTerrain):
            fact["block"] = subject.block
        return {"source": "LOOK", "sample_sequence": self.sequence, "subject": fact}

    def present(self, frame):
        # Ordinary unrelated frames do not expire an observed interest.
        # A current contradiction, a new vantage without the same witnessed
        # subject, or a genuinely covered absence retires it as a live topic.
        if frame.sequence < self.sequence or frame.body_change or self.contradicted(frame):
            return False
        view, objects = frame.look_focus, frame.observed_objects
        origin = frame.subject_origin or (view.origin if view is not None else None)
        if isinstance(self.subject, LookEntity):
            subject = self.subject
            def same(row):
                return (row.entity_id, row.born_seq, row.kind) == (subject.entity_id, subject.born_seq, subject.kind)
            if ((view is not None and any(same(r) for r in view.entities))
                    or any(same(r) for r in frame.nearby_subjects or ())):
                return True
            if (frame.nearby_subjects_complete is True and frame.subject_scope == self.scope
                    and frame.nearby_subjects is not None and origin is not None
                    and frame.nearby_subjects_range is not None
                    and math.dist(origin, subject.position) <= frame.nearby_subjects_range
                    and not any(r.entity_id == subject.entity_id and r.born_seq is None
                                for r in frame.nearby_subjects)):
                return False
        else:
            cell, block = self.subject.cell, self.subject.block
            if ((objects is not None and any(r.key[:3] == cell and r.block == block for r in objects.current_blocks))
                    or view is not None and any(r.cell == cell and r.block == block for r in view.terrain)):
                return True
        # A changed actual occupied cell is meaningful, unlike a raw frame
        # number. A matching fresh sighting above can retain the interest.
        return (self.origin is None or origin is None
                or tuple(map(math.floor, self.origin)) == tuple(map(math.floor, origin)))

    def contradicted(self, frame):
        """Positive scope/identity/cell contradiction, not age or lack of coverage."""
        view, objects = frame.look_focus, frame.observed_objects
        if (frame.subject_scope is not None and frame.subject_scope != self.scope
                or view is not None and view.scope != self.scope
                or objects is not None and objects.scope != self.scope
                or any(c.key[:2] != self.scope for c in frame.environment_cells)):
            return True
        if isinstance(self.subject, LookEntity):
            return (view is not None and any(
                row.entity_id == self.subject.entity_id
                and (row.born_seq, row.kind) != (self.subject.born_seq, self.subject.kind)
                for row in view.entities
            ) or any(
                row.entity_id == self.subject.entity_id
                and (row.born_seq is not None and row.born_seq != self.subject.born_seq
                     or row.kind is not None and row.kind != self.subject.kind)
                for row in frame.nearby_subjects or ()
            ))
        cell, block = self.subject.cell, self.subject.block
        return (
            any(c.key[2:] == cell and (c.kind == "air" or c.kind == "flower" and block not in _FLOWERS)
                for c in frame.environment_cells)
            or objects is not None and any(b.key[:3] == cell and b.block != block for b in objects.blocks)
            or view is not None and (
                any(t.cell == cell and t.block != block for t in view.terrain)
                or view.front_surface is not None
                and (view.front_surface.x, view.front_surface.y, view.front_surface.z) == cell
                and view.front_surface.block != block
            )
        )


def _position(value):
    return (
        type(value) is tuple and len(value) == 3
        and all(type(v) in (float, int) and abs(v) <= bound
                for v, bound in zip(value, _MAX_AXIS, strict=True))
    )


def _valid_front_surface(view):
    row = view.front_surface
    if row is None:
        return True
    if (
        view.witness is None or type(row) is not LookSurface
        or type(row.block) is not str or _BLOCK.fullmatch(row.block) is None
        or row.block in {"air", "cave_air", "void_air", "unknown"}
        or type(row.distance) is not int or not 1 <= row.distance <= 5
        or any(type(v) is not int for v in (row.x, row.y, row.z))
        or not _position((row.x, row.y, row.z))
    ):
        return False
    x, y, z = view.origin
    # Eye height stays native. Require the cell to meet the possible horizontal
    # eye ray; the exact collision and loaded-column witness stays native.
    vertical = max(0.0, row.y - (y + 2), y - (row.y + 1))
    lo, hi = 0.0, 5.0
    for origin, direction, block in (
        (x, -math.sin(view.sample_yaw), row.x), (z, -math.cos(view.sample_yaw), row.z),
    ):
        if abs(direction) <= 1e-9:
            if not block - 1e-9 <= origin <= block + 1 + 1e-9:
                return False
            continue
        start, stop = sorted(((block - origin) / direction, (block + 1 - origin) / direction))
        lo, hi = max(lo, start), min(hi, stop)
    return lo <= hi + 1e-9 and math.hypot(lo, vertical) <= row.distance + 1e-9


def _terrain_geometry(view, row):
    dx = (row.x + 0.5) - view.origin[0]
    dz = (row.z + 0.5) - view.origin[2]
    forward = -dx * math.sin(view.sample_yaw) - dz * math.cos(view.sample_yaw)
    lateral = -dx * math.cos(view.sample_yaw) + dz * math.sin(view.sample_yaw)
    return math.hypot(dx, dz), forward, lateral


def _valid_terrain_kind(row, floor):
    block = row.block
    if row.kind == "chest":
        return block in _CHESTS
    if row.kind == "tree_part":
        return block.endswith(("_log", "_leaves"))
    if row.kind in ("water", "water_edge"):
        return block == "water"
    if row.kind == "drop_opening":
        return block in _AIR and row.y == floor
    if row.kind == "rise":
        return observed_block_name(block) and block not in {"water", "lava"} and row.y > floor
    if row.kind == "descent":
        return observed_block_name(block) and block not in {"water", "lava"} and row.y < floor
    if row.kind == "block":
        return observed_block_name(block) and block not in {"water", "lava"} and row.y > floor
    # Historical typed feature token is read-compatible only.
    return (
        row.kind == "unclassified_block"
        and block not in _AIR | _CHESTS | _FLOWERS | {"void_air", "unknown", "entity", "water", "lava"}
        and not block.endswith(("_log", "_leaves"))
    )


def _valid_terrain(view):
    if (
        type(view.terrain) is not tuple or len(view.terrain) > LOOK_TERRAIN_LIMIT
        or (view.witness is None and view.terrain)
    ):
        return False
    floor = math.floor(view.origin[1]) - 1
    kinds = set()
    cells = set()
    if view.front_surface is not None:
        surface = view.front_surface
        cells.add((surface.x, surface.y, surface.z))
    for row in view.terrain:
        if (
            type(row) is not LookTerrain or type(row.kind) is not str
            or type(row.block) is not str or _BLOCK.fullmatch(row.block) is None
            or (row.kind, row.block if row.kind == "block" else None) in kinds
            or any(type(v) is not int for v in row.cell) or not _position(row.cell)
            or row.cell in cells or not floor - 2 <= row.y <= floor + 2
            or not _valid_terrain_kind(row, floor)
        ):
            return False
        dist, forward, _ = _terrain_geometry(view, row)
        if not 6 - 1e-9 <= dist <= 12 + 1e-9 or forward < _COS_30 * dist - 1e-9:
            return False
        kinds.add((row.kind, row.block if row.kind == "block" else None))
        cells.add(row.cell)
    return True


def valid_look_view(view, sequence=None):
    if view is None:
        return True
    if (
        type(view) is not LookView or type(view.level) is not str or _WORLD.fullmatch(view.level) is None
        or type(view.epoch) is not int or not 1 <= view.epoch < 2**53
        or type(view.yaw) not in (int, float) or not -math.pi <= view.yaw <= math.pi
        or type(view.directional) is not bool or view.direction not in LOOK_DIRECTIONS
        or (view.direction != "forward" and (not view.directional or view.witness is None))
        or not _position(view.origin) or type(view.entities) is not tuple
        or len(view.entities) > LOOK_ENTITY_LIMIT
        or (view.witness is None and view.entities)
        or (view.witness is not None and (
            type(view.witness) is not str or _WITNESS.fullmatch(view.witness) is None
        ))
    ):
        return False
    if not _valid_front_surface(view) or not _valid_terrain(view):
        return False
    seen = set()
    forward_x, forward_z = -math.sin(view.sample_yaw), -math.cos(view.sample_yaw)
    for row in view.entities:
        if (
            type(row) is not LookEntity or type(row.entity_id) is not int or not 0 <= row.entity_id < 2**31
            or row.entity_id in seen or type(row.born_seq) is not int or not 0 < row.born_seq < 2**53
            or (sequence is not None and row.born_seq > sequence)
            or (row.kind != "player" and not observed_entity_kind(row.kind))
            or not _position(row.position)
        ):
            return False
        dx, dy, dz = (p - q for p, q in zip(row.position, view.origin, strict=True))
        horizontal = math.hypot(dx, dz)
        if (
            not 16 + 1e-9 < math.hypot(dx, dy, dz) <= 40 + 1e-9 or horizontal <= 1e-9
            or dx * forward_x + dz * forward_z < horizontal * _COS_30 - 1e-9
        ):
            return False
        seen.add(row.entity_id)
    return True


def look_targets(perception):
    frame = perception.body_frame
    view = frame.look_focus if frame is not None else None
    if view is None or not perception.operation_ready("LOOK"):
        return ()
    if view.witness is not None:
        # A settled directional sample is still a current pose observation.
        # It cannot revive itself, but other directions may receive a fresh
        # native before probe without waiting for unrelated body traffic.
        return tuple(t for t in view.targets if t != view.target) if view.directional else ()
    return view.targets


def look_target(perception):
    return next(iter(look_targets(perception)), None)


def look_correlated(target, before, after, witness):
    return (
        type(witness) is str and _WITNESS.fullmatch(witness) is not None
        and before is not None and after is not None and before.witness is None
        and after.witness == witness and target in before.targets and after.target == target
        and before.directional == after.directional and before.pose == after.pose
    )


def focus_prompt(view, sequence):
    prompt = {
        "sample_sequence": sequence,
        "entities": [
            {"kind": row.kind, "distance": round(math.dist(row.position, view.origin), 1)}
            for row in view.entities
        ],
    }
    if view.direction != "forward":
        prompt["direction"] = view.direction
    if view.front_surface is not None:
        row = view.front_surface
        prompt["front_surface"] = {"block": row.block, "distance": row.distance}
    if view.terrain:
        rows = []
        for row in view.terrain:
            distance, forward, lateral = _terrain_geometry(view, row)
            angle = math.atan2(lateral, forward)
            bearing = "front" if abs(angle) <= math.pi / 12 else "left" if angle > 0 else "right"
            rows.append({"kind": row.kind, "block": row.block, "distance": round(distance, 1), "bearing": bearing})
        prompt["terrain"] = rows
    return prompt
