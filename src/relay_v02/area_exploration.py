"""Bounded area novelty proxies; never visibility, absence, path or action evidence."""

from dataclasses import dataclass, field
from math import ceil, cos, floor, hypot, isfinite, sin, sqrt
from time import monotonic

from .look import valid_look_view
from .walk import FRONTIER_DISTANCE, frontier_views, valid_walk_view

AREA_GOAL = "exploration:OPEN_VIEW:self"
AREA_STRENGTH = 0.07
IDLE_VIEW = "IDLE_EXPLORE"
_NORMAL = 16
_LOOK = 40
_CAP = 8192
_COS_30 = sqrt(3) / 2


def _cells(x, z, size, outer, vector=None):
    points = set()
    for i in range(floor((x - outer) / size), floor((x + outer) / size) + 1):
        for j in range(floor((z - outer) / size), floor((z + outer) / size) + 1):
            dx, dz = (i + 0.5) * size - x, (j + 0.5) * size - z
            ds = dx * dx + dz * dz
            if ds > outer * outer:
                continue
            if vector is not None and (
                ds <= _NORMAL * _NORMAL or dx * vector[0] + dz * vector[1] < sqrt(ds) * _COS_30 - 1e-9
            ):
                continue
            points.add((i, j))
    return frozenset(points)


def _direction(yaw, control):
    s, c = sin(yaw), cos(yaw)
    return {"forward": (-s, -c), "left": (-c, s), "right": (c, -s), "back": (s, c)}[control]


def _pair(value):
    return type(value) is tuple and len(value) == 2 and all(
        type(n) in (int, float) and isfinite(n) for n in value
    )


def _move_pose(frame, view, walk=None):
    walk = frame.walk if walk is None else walk
    if not valid_walk_view(walk):
        return None
    origin = getattr(walk, "origin_xz", None)
    vector = getattr(walk, "direction_xz", None)
    if origin is None and vector is None:
        return ((view.origin[0], view.origin[2]), _direction(view.yaw, walk.control)) if view else None
    if not _pair(origin) or max(map(abs, origin)) > 30_000_000 or not _pair(vector) or (
        abs(hypot(*vector) - 1) > 1e-8
    ):
        return None
    if view is not None and (origin != (view.origin[0], view.origin[2]) or any(
        abs(a - b) > 1e-8 for a, b in zip(vector, _direction(view.yaw, walk.control), strict=True)
    )):
        return None
    return origin, vector


def _observed_position(frame):
    facts = {row.type: row.value for row in frame.percepts
             if row.subject == "self" and row.type in {"PositionX", "PositionY", "PositionZ"}}
    cell = tuple(facts.get("Position" + axis) for axis in "XYZ")
    return cell if all(type(v) is int for v in cell) else None


@dataclass(frozen=True)
class FrontierAttempt:
    scope: tuple
    cell: tuple[int, int, int]
    heading: tuple[int, int]
    control: str = field(compare=False)
    evidence: tuple
    sequence: int | None = field(default=None, compare=False)


@dataclass(frozen=True)
class StoppedRouteFact:
    """An observed stop, not a claim that a remote obstacle is understood."""

    attempt: FrontierAttempt
    reason: str | None
    sequence: int
    observed_at: int
    blocked: bool

    @property
    def cell(self):
        return self.attempt.cell

    @property
    def heading(self):
        return self.attempt.heading

    @property
    def scope(self):
        return self.attempt.scope

    @property
    def evidence(self):
        return self.attempt.evidence

    def view(self):
        return dict(cell=self.cell, heading=self.heading, reason=self.reason,
                    sequence=self.sequence, observed_at=self.observed_at, blocked=self.blocked,
                    evidence=self.evidence)


def _local_evidence(frame):
    # No time, floating position or transient walk grant. Use only observed
    # material changes, not an inference about the state of an unread cell.
    features = tuple(sorted((row.kind, row.bearing, row.distance)
                            for row in frame.environment_features or ()))
    cells = tuple(sorted((cell.key, cell.kind)
                         for cell in frame.environment_cells))
    # Adjacent wall observations are separate from environment_cells.
    # Losing or gaining a current sample changes what can be judged, not
    # proof of removal. Include observed block names and cells (not refs).
    objects = frame.observed_objects
    blocks = (tuple(sorted(block.key for block in objects.current_blocks))
              if objects is not None else None)
    return features, cells, tuple(sorted(set(frame.observed_entity_kinds))), blocks


class AreaExploration:
    def __init__(self):
        self._scope = None
        self._sequence = -1
        self._reset()

    def _reset(self):
        self._normal = self._attempted = frozenset()
        self._full = False
        self._pose = self._frame = self._probe = self._move = self._look_key = None
        self._move_cache = {}
        self._frontier_pose = None
        self._frontier_cache = {}
        self._visited = {}
        self._blocked = {}
        self._uncertain = {}
        self._obstructions = {}
        self._reviewed_obstructions = {}

    def _remember(self, name, additions):
        old = getattr(self, name)
        if additions <= old:
            return
        if len(old | additions) > _CAP:
            self._full = True  # Never age out and call old observations fresh.
        else:
            setattr(self, name, old | additions)
            if name == "_normal":
                self._frontier_cache.clear()

    def observe(self, frame, body_epoch, *, track_location=False):
        identity = (frame.self_id, frame.session_id, body_epoch)
        if self._scope is not None and identity != self._scope[:3]:
            self._scope = None
            self._sequence = -1
            self._reset()
        if frame.sequence <= self._sequence:
            return
        self._sequence = frame.sequence
        if frame.body_change is not None:
            self._scope = None
            self._reset()
            return
        view = frame.look_focus
        if view is not None and (not valid_look_view(view, frame.sequence) or (
            view.witness is not None and frame.native_probe != view.witness[:-7] + ":after:0"
        )):
            self._frame = self._move = None
            return
        move = _move_pose(frame, view)
        cell = _observed_position(frame) if track_location else None
        known_scope = (view.scope if view is not None else
                       frame.observed_objects.scope if track_location and frame.observed_objects is not None else None)
        if known_scope is not None:
            scope = (*identity, *known_scope)
            if self._scope != scope:
                # The first named world can qualify the same life's provisional
                # ordinary footprint. Existing named scopes never merge.
                if self._scope != (*identity, None, None):
                    self._reset()
                self._scope = scope
        elif (move is not None or cell is not None) and self._scope is None:
            self._scope = (*identity, None, None)
        if view is None and move is None and cell is None:
            self._frame = self._move = None
            return
        self._frame, self._move = frame, move
        if view is not None:
            x, z = view.origin[0], view.origin[2]
        elif move is not None:
            x, z = move[0]
        else:
            x, z = cell[0] + 0.5, cell[2] + 0.5
        if track_location:
            self._frontier_pose = cell if cell is not None else (
                floor(x), floor(view.origin[1]) if view is not None else 0, floor(z)
            )
        if not self._full and (x, z) != self._pose:
            self._remember("_normal", _cells(x, z, 2, _NORMAL))
            self._pose = x, z
            self._move_cache.clear()
        if not self._full and view is not None:
            key = x, z, view.yaw
            if key != self._look_key:
                self._look_projection = _cells(x, z, 4, _LOOK, _direction(view.yaw, "forward"))
                self._look_key = key
            if view.witness is not None and view.witness != self._probe:
                projection = _cells(x, z, 4, _LOOK, _direction(view.yaw, view.direction))
                self._remember("_attempted", projection)
                self._probe = view.witness

    def fresh_look(self, frame, target=None):
        if self._full or self._frame is not frame or frame is None or (
            frame.look_focus is None or (frame.look_focus.witness is not None and not frame.look_focus.directional)
        ):
            return False
        view = frame.look_focus
        direction = view.direction_for(target) if target is not None else "forward"
        if direction is None:
            return False
        projection = _cells(view.origin[0], view.origin[2], 4, _LOOK, _direction(view.yaw, direction))
        new = projection - self._attempted
        return len(new) >= max(2, ceil(0.2 * len(projection)))

    def fresh_fixed(self, frame, cell):
        """A fixed endpoint may serve an existing exploration purpose.

        A nearby solid block alone is not an instruction to approach it;
        compare the same bounded ordinary coverage used for directional MOVE.
        """
        return (not self._full and self._frame is frame and self._pose is not None
                and bool(_cells(cell[0] + .5, cell[2] + .5, 2, _NORMAL) - self._normal))

    def fresh_move(self, frame):
        if self._full or self._frame is not frame or self._move is None:
            return False
        (x, z), (dx, dz) = self._move
        key = dx, dz
        if key not in self._move_cache:
            # One active step offers at most four axes per stable pose.
            if len(self._move_cache) >= 4:
                self._move_cache.clear()
            self._move_cache[key] = bool(_cells(x + dx, z + dz, 2, _NORMAL) - self._normal)
        return self._move_cache[key]


    def _unknown(self, cell, heading):
        if self._full:
            return 0
        key = cell, heading
        if key not in self._frontier_cache:
            if len(self._frontier_cache) >= 32:
                self._frontier_cache.clear()
            x, _, z = cell
            dx, dz = (v / 1000 for v in heading)
            # A directional horizon is just an expected observation footprint.
            # It is not evidence of traversability or remote absence.
            self._frontier_cache[key] = len(
                _cells(x + 0.5 + dx * FRONTIER_DISTANCE,
                       z + 0.5 + dz * FRONTIER_DISTANCE, 2, _NORMAL) - self._normal
            )
        return self._frontier_cache[key]

    def has_unexamined_area(self):
        pose = self._frontier_pose
        return pose is not None and any(self._unknown(pose, heading)
            for heading in ((1000, 0), (-1000, 0), (0, 1000), (0, -1000)))

    def move_attempts(self, frame):
        if self._scope is None or self._frame is not frame or self._move is None:
            return ()
        attempts = []
        cell = _observed_position(frame)
        if cell is None:
            return ()
        # Each direction is a separate current Body grant. Only its own
        # material failure key can suppress it; neighboring exits are not
        # inferred from any admitted route.
        evidence = _local_evidence(frame)
        for walk in frontier_views(frame.walk):
            move = _move_pose(frame, frame.look_focus, walk)
            if move is None or walk.origin_xz is None or walk.direction_xz is None:
                continue
            origin, vector = move
            if cell[0] != floor(origin[0]) or cell[2] != floor(origin[1]):
                continue
            attempt = FrontierAttempt(self._scope, cell, tuple(round(v * 1000) for v in vector),
                                      walk.control, evidence, frame.sequence)
            if attempt not in self._blocked and attempt not in self._uncertain:
                attempts.append(attempt)
        return tuple(attempts)

    def move_attempt(self, frame):
        # Compatibility for one-lane consumers and the original diagnostics.
        return next(iter(self.move_attempts(frame)), None)

    @staticmethod
    def _remember_attempt(history, key):
        # History exhaustion must never disable current Body authority.
        # Keep recent outcomes in each bounded, independent history.
        if key not in history and len(history) >= _CAP:
            history.pop(next(iter(history)))
        history[key] = None

    @staticmethod
    def _route(attempt):
        return attempt.scope, attempt.cell, attempt.heading

    def visited(self, attempt):
        return self._route(attempt) in self._visited

    @property
    def coverage_marker(self):
        # Not a visibility guarantee; only an unchanged bounded observation
        # footprint can support a conclusion of no new exploration progress.
        return None if self._full else len(self._normal)

    def expected_gain(self, attempt):
        return self._unknown(attempt.cell, attempt.heading)

    def current_obstructions(self, frame):
        """Only records supported by the current local observation."""
        if self._scope is None or self._frame is not frame or frame is None:
            return ()
        cell = _observed_position(frame)
        if cell is None or frame.body_change is not None:
            return ()
        evidence = _local_evidence(frame)
        return tuple(record for key, record in self._obstructions.items()
                     if key.scope == self._scope and key.cell == cell
                     and key.evidence == evidence)

    def new_obstructions(self, frame):
        return tuple(record for record in self.current_obstructions(frame)
                     if record.attempt not in self._reviewed_obstructions)

    def review_obstruction(self, record):
        """Consume one review of matching evidence, not a timer or a route."""
        if (record not in self.current_obstructions(self._frame)
                or record.attempt in self._reviewed_obstructions):
            return False
        self._remember_attempt(self._reviewed_obstructions, record.attempt)
        return True

    def finish_move(self, attempt, frame, *, blocked, uncertain=False, reason=None):
        if attempt.scope != self._scope:
            return
        if not blocked and not uncertain:
            self._remember_attempt(self._visited, self._route(attempt))
            return
        history = self._blocked if blocked else self._uncertain
        landing = None
        if frame is not None and (frame.self_id, frame.session_id) == attempt.scope[:2] and (
            frame.body_change is None
            and (attempt.sequence is None or frame.sequence > attempt.sequence)
        ):
            scope = frame.look_focus or frame.observed_objects
            if scope is None or tuple(scope.scope) == attempt.scope[3:]:
                cell = _observed_position(frame)
                if cell is not None:
                    landing = FrontierAttempt(
                        attempt.scope, cell, attempt.heading, attempt.control,
                        _local_evidence(frame), frame.sequence)
        # A witnessed displacement is not an impossible departure. Suppress
        # only the local stopped segment under matching evidence, whether the
        # result was blocked or uncertain. No exact terminal observation or
        # no displacement retains the conservative original-attempt guard.
        if landing is None or landing.cell == attempt.cell:
            self._remember_attempt(history, attempt)
        if landing is not None:
            self._remember_attempt(history, landing)
            if landing not in self._obstructions and len(self._obstructions) >= _CAP:
                self._obstructions.pop(next(iter(self._obstructions)))
            self._obstructions[landing] = StoppedRouteFact(
                landing, reason, frame.sequence, frame.observed_at, blocked)


def validate_idle_seconds(seconds):
    if seconds is not None and (type(seconds) not in (int, float) or not 1 <= seconds <= 600):
        raise ValueError("idle_explore_seconds must be between 1 and 600")


class IdleView:
    """One observation-driven waiting episode; nothing schedules a model by a clock."""

    def __init__(self, seconds, clock=None):
        validate_idle_seconds(seconds)
        self.seconds = seconds
        self.clock = monotonic if clock is None else clock
        self.generation = 0
        self.scope = None
        self.sample = None
        self.seen = set()
        self.progress()

    def progress(self):
        self.generation += 1
        self.since = None
        self.mature = self.spent = False
        self.deferred = set()

    def pause(self):
        self.since = None
        self.mature = False

    def note(self, frame, epoch, *, quiet):
        if frame is self.sample:
            return
        self.sample = frame
        owner = (frame.self_id, frame.session_id, epoch)
        old_world = self.scope[3] if self.scope is not None and self.scope[:3] == owner else None
        world = frame.look_focus or frame.observed_objects
        scope = (*owner, world.scope if world is not None else
                 frame.environment_cells[0].key[:2] if frame.environment_cells else old_world)
        if scope != self.scope or frame.body_change:
            self.scope = scope
            self.seen.clear()
            self.progress()

        # New, positive observed kinds are a stimulus. Clock, frame IDs,
        # coordinates, HP jitter, and gaps in coverage are not.
        facts = {("entity", k) for k in frame.observed_entity_kinds}
        facts.update(("feature", v.kind) for v in frame.environment_features or ())
        if frame.observed_objects is not None:
            facts.update(("block", b.block) for b in frame.observed_objects.blocks)
            facts.update(("drop", d.item) for d in frame.observed_objects.drops)
        focus = frame.look_focus
        if (focus is not None and focus.witness is not None
                and frame.native_probe == focus.witness[:-7] + ":after:0"):
            facts.update(("entity", e.kind) for e in focus.entities)
            facts.update(("surface", t.kind) for t in focus.terrain)
        new = facts - self.seen
        if new and len(self.seen | new) <= 512:
            self.seen.update(new)
            self.progress()

        if not quiet:
            self.pause()
        elif not self.spent:
            now = self.clock()
            if self.since is None:
                self.since = now
            self.mature = now - self.since >= self.seconds

    def defer(self, generation, keys):
        if generation != self.generation:
            return
        self.deferred.update(keys)
        if len(self.deferred) > 64:
            self.deferred.clear()
            self.spend(generation)  # No eviction then recycling on a crowded premise.
        if not self.spent:
            self.since = self.clock()
            self.mature = False

    def spend(self, generation):
        if generation == self.generation:
            self.spent = True
            self.pause()
