"""Bounded area novelty proxies; never visibility, absence, path or action evidence."""

from dataclasses import dataclass, field
from math import ceil, cos, floor, hypot, isfinite, sin, sqrt
from time import monotonic

from .experience_confidence import OBSERVED_HALF_LIFE_MS, decayed_weight
from .look import valid_look_view
from .recent import remember_recent
from .walk import FRONTIER_DISTANCE, frontier_views, valid_walk_view

AREA_GOAL = "exploration:OPEN_VIEW:self"
AREA_STRENGTH = 0.07
IDLE_VIEW = "IDLE_EXPLORE"
_NORMAL = 16
_LOOK = 40
_CAP = 8192
_COS_30 = sqrt(3) / 2
_FADING_SEARCH_REASONS = frozenset(("PLAN_NO_PROGRESS", "TERRAIN_UNKNOWN", "ENTITY_UNKNOWN", "TIME_LIMIT", "DISTANCE_LIMIT"))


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
    search_evidence: tuple | None = field(default=None, compare=False)
    local_destination: tuple[int, int, int] | None = None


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


def _search_evidence(frame):
    # A search motive may genuinely change when a different food/resource
    # appears. This is not evidence that a stopped physical route reopened.
    features = tuple(sorted((row.kind, row.bearing, row.distance)
                            for row in frame.environment_features or ()))
    cells = tuple(sorted((cell.key, cell.kind) for cell in frame.environment_cells))
    objects = frame.observed_objects
    blocks = (tuple(sorted(block.key for block in objects.current_blocks))
              if objects is not None else None)
    return features, cells, tuple(sorted(set(frame.observed_entity_kinds))), blocks


def _local_evidence(frame, cell, heading, control, scope, *, span=FRONTIER_DISTANCE):
    # The stopped cell and attempted world heading define a conservative
    # local corridor, not a claim about the Native edge that failed.
    # Include adjacent alternatives as well as observed cells along the
    # frontier. A distant off-route object or a new species name is not
    # evidence that this movement has become possible.
    x, _, z = cell
    hx, hz = (v / 1000 for v in heading)

    def relevant(px, pz):
        dx, dz = px - x, pz - z
        if max(abs(dx), abs(dz)) <= 1:
            return True
        if heading == (0, 0):
            return False  # Idle NO_LANE has no witnessed attempted direction.
        along = dx * hx + dz * hz
        lateral = abs(dx * hz - dz * hx)
        return 0 <= along <= span and lateral <= 1

    cells = tuple(sorted((row.key, row.kind) for row in frame.environment_cells
                         if row.key[:2] == scope and relevant(row.x, row.z)))
    objects = frame.observed_objects
    blocks = (tuple(sorted(block.key for block in objects.current_blocks
                           if relevant(block.x, block.z)))
              if objects is not None and objects.scope == scope else ())
    # Legacy Bodies lack absolute environment cells. A current feature
    # aligned with the requested control is a coarse, bounded fallback;
    # observations in other relative bearings cannot reopen this route.
    bearing = "front" if control == "forward" else control
    features = (() if cells or blocks else
                None if frame.environment_features is None else
                tuple(sorted((row.kind, row.bearing, row.distance)
                             for row in frame.environment_features if row.bearing == bearing)))
    # Nearby kinds lack position and identity. Keep only actually positioned
    # subjects whose cells could affect the local route, not continuous
    # coordinate jitter or the names of unrelated arrivals.
    subjects = frame.nearby_subjects
    origin = frame.subject_origin
    if subjects is None or origin is None or frame.subject_scope != scope:
        occupants = None
    else:
        rows = []
        for row in subjects:
            px, py, pz = (floor(a + b) for a, b in zip(origin, row.relative_position, strict=True))
            rows.append((row.entity_id, row.born_seq, px, py, pz, relevant(px, pz)))
        # This positive bounded sample is not an absence proof for unread
        # entities. Coverage alone can change because of a distant arrival.
        occupants = tuple(sorted(rows))
    stance = tuple(sorted((row.type, row.value) for row in frame.percepts
                          if row.subject == "self" and row.type in {
                              "BodyInWater", "BodySubmerged", "WaterGrounded"}))
    return features, cells, occupants, blocks, stance

def local_material_changed(before, after, reason=None):
    """Only conflicting positive observations reopen a stopped tactic.

    A missing sample is not a changed block. Dynamic occupancy matters
    only when the stop was actually attributed to occupancy.
    """
    f0, c0, o0, b0, s0 = before
    f1, c1, o1, b1, s1 = after
    def differs(a, b):
        return any(a[k] is not None and b[k] is not None and a[k] != b[k]
                   for k in a.keys() & b.keys())
    if differs(dict(c0), dict(c1)) or differs(
        {r[:3]: r[3] for r in b0}, {r[:3]: r[3] for r in b1}
    ) or differs(dict(s0), dict(s1)):
        return True
    if not (c0 or b0 or c1 or b1) and f0 is not None and f1:
        # Legacy coarse, aligned positive observations only.
        if set(f1) - set(f0):
            return True
    if reason == "ENTITY_OCCUPIED" and o0 is not None and o1 is not None:
        return differs({r[:2]: r[2:5] for r in o0 if r[5]}, {r[:2]: r[2:5] for r in o1})
    return False

def local_readback_changed(before, readback):
    """An accepted, correlated edit is a positive observation, even if omitted later."""
    _, cells, _, blocks, _ = before
    cell = readback.key[2:]
    exact = {row[:3]: row[3] for row in blocks}.get(cell)
    if exact is not None:
        return exact != readback.kind
    previous = dict(cells).get(readback.key)
    # Coarse EnvironmentCell kinds are not registry material names.
    return previous is not None and ((previous == "air") != (readback.kind == "air"))


class AreaExploration:
    def __init__(self):
        self._scope = None
        self._sequence = -1
        self._reset()

    def _reset(self):
        self._normal = {}
        self._attempted = {}
        self._coverage_revision = 0
        self._full = False
        self._pose = self._frame = self._probe = self._move = self._look_key = None
        self._move_cache = {}
        self._frontier_pose = None
        self._frontier_cache = {}
        self._boundary_cache = {}
        self._visited = {}
        self._blocked = {}
        self._uncertain = {}
        self._obstructions = {}
        self._reviewed_obstructions = {}
        self._stopped_searches = {}

    def _remember(self, name, additions):
        recent = getattr(self, name)
        # A bounded local footprint must remain usable after arbitrary travel.
        # Forgetting an old cell makes its coverage uncertain, not unseen for
        # certain. Keep the present positive footprint and retire older cells.
        if len(additions) > _CAP:
            self._full = True  # local footprint too large to describe safely
            return
        changed = bool(additions - recent.keys())
        for cell in sorted(additions):
            remember_recent(recent, cell, None, _CAP)
        if name == "_normal" and changed:
            self._coverage_revision += 1
            self._frontier_cache.clear()
            self._boundary_cache.clear()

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
                       frame.observed_objects.scope if track_location and frame.observed_objects is not None else
                       frame.subject_scope if track_location and frame.subject_origin is not None else None)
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
        if (frame.terrain_readback is not None and self._scope is not None
                and self._scope == (*identity, *frame.terrain_readback.key[:2])):
            self._retire_edited_routes(frame.terrain_readback)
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

    def _retire_edited_routes(self, readback):
        # Rare correlated edit, not a full-history scan on ordinary ticks.
        for history in (self._blocked, self._uncertain):
            for key, old in tuple(history.items()):
                if local_readback_changed(old.evidence, readback):
                    history.pop(key)
                    self._obstructions.pop(old, None)
                    self._reviewed_obstructions.pop(old, None)
        for old in tuple(self._obstructions):
            if local_readback_changed(old.evidence, readback):
                self._obstructions.pop(old)
                self._reviewed_obstructions.pop(old, None)
        for key, (departure, landing, _, _) in tuple(self._stopped_searches.items()):
            if (local_readback_changed(departure.evidence, readback)
                    or local_readback_changed(landing.evidence, readback)):
                self._stopped_searches.pop(key)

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
        new = projection - self._attempted.keys()
        return len(new) >= max(2, ceil(0.2 * len(projection)))

    def fresh_fixed(self, frame, cell):
        """A fixed endpoint may serve an existing exploration purpose.

        A nearby solid block alone is not an instruction to approach it;
        compare the same bounded ordinary coverage used for directional MOVE.
        """
        return (not self._full and self._frame is frame and self._pose is not None
                and bool(_cells(cell[0] + .5, cell[2] + .5, 2, _NORMAL) - self._normal.keys()))

    def fresh_move(self, frame):
        if self._full or self._frame is not frame or self._move is None:
            return False
        (x, z), (dx, dz) = self._move
        key = dx, dz
        if key not in self._move_cache:
            # One active step offers at most four axes per stable pose.
            if len(self._move_cache) >= 4:
                self._move_cache.clear()
            self._move_cache[key] = bool(_cells(x + dx, z + dz, 2, _NORMAL) - self._normal.keys())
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
                       z + 0.5 + dz * FRONTIER_DISTANCE, 2, _NORMAL) - self._normal.keys()
            )
        return self._frontier_cache[key]

    def has_unexamined_area(self):
        # Finite retained local footprints cannot establish that everything
        # beyond them is observed. This is an exploration interest, not a
        # positive observation of an unknown destination or a walk grant.
        # A temporarily missing sample is not proof of complete coverage.
        # Exact current frame/pose are still required for any physical move.
        return (self._scope is not None and self._frontier_pose is not None
                and not self._full)

    def boundary_distance(self, attempt):
        """First prospective footprint outside retained coverage along a heading.

        Nominal distances are multiples of the existing single-MOVE horizon;
        they describe an observation proxy, never a route or World boundary.
        An earlier actual stop can still prevent the next physical MOVE.
        """
        if (self._full or self._frame is None or self._scope is None
                or attempt.scope != self._scope or attempt.cell != self._frontier_pose):
            return None
        cell, heading = attempt.cell, attempt.heading
        dx, dz = (v / 1000 for v in heading)
        # The Body supplies a unit vector, then quantizes each component to
        # thousandths. Reject non-directional or invalid input rather than
        # claiming a distant frontier.
        if abs(hypot(dx, dz) - 1) > .001:
            return None
        key = cell, heading
        if key not in self._boundary_cache:
            if len(self._boundary_cache) >= 32:
                self._boundary_cache.clear()
            if self._unknown(cell, heading):
                self._boundary_cache[key] = FRONTIER_DISTANCE
            else:
                x, _, z = cell
                # Each nominal step has a distinct center tile (at least one
                # component advances >2 blocks). That tile is in the footprint,
                # so at most len(retained cells)+1 tests can all be needed.
                for step in range(2, len(self._normal) + 2):
                    distance = step * FRONTIER_DISTANCE
                    px, pz = x + .5 + dx * distance, z + .5 + dz * distance
                    if ((floor(px / 2), floor(pz / 2)) not in self._normal or
                            _cells(px, pz, 2, _NORMAL) - self._normal.keys()):
                        self._boundary_cache[key] = distance
                        break
        return self._boundary_cache.get(key)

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
        search_evidence = _search_evidence(frame)
        for walk in frontier_views(frame.walk):
            move = _move_pose(frame, frame.look_focus, walk)
            if move is None or walk.origin_xz is None or walk.direction_xz is None:
                continue
            origin, vector = move
            if cell[0] != floor(origin[0]) or cell[2] != floor(origin[1]):
                continue
            heading = tuple(round(v * 1000) for v in vector)
            evidence = _local_evidence(frame, cell, heading, walk.control, self._scope[3:])
            attempt = FrontierAttempt(self._scope, cell, heading, walk.control, evidence,
                                      frame.sequence, search_evidence)
            if not self._stopped(attempt):
                attempts.append(attempt)
        return tuple(attempts)

    def local_step_attempt(self, frame, place):
        """A separate current exact adjacent grant, never a failed long frontier."""
        if self._scope is None or self._frame is not frame or place.kind != "step":
            return None
        cell = _observed_position(frame)
        if cell is None or abs(place.x-cell[0])+abs(place.z-cell[2]) != 1 or not -3 <= place.y-cell[1] <= 1:
            return None
        heading = ((place.x-cell[0])*1000, (place.z-cell[2])*1000)
        # World-aligned local evidence; no inferred pose or distant route.
        evidence = _local_evidence(frame, cell, heading, "forward", self._scope[3:], span=1)
        attempt = FrontierAttempt(self._scope, cell, heading, "forward", evidence,
                                  frame.sequence, local_destination=place.cell)
        return None if self._stopped(attempt) else attempt

    @staticmethod
    def _evidence_for(frame, attempt, cell=None):
        return _local_evidence(frame, cell if cell is not None else attempt.cell, attempt.heading,
                               attempt.control, attempt.scope[3:],
                               span=1 if attempt.local_destination is not None else FRONTIER_DISTANCE)

    def _stopped(self, attempt):
        key = self._route(attempt)
        for history in (self._blocked, self._uncertain):
            old = history.get(key)
            if old is None:
                continue
            record = self._obstructions.get(old)
            if local_material_changed(old.evidence, attempt.evidence,
                                      record.reason if record else None):
                history.pop(key)
                self._obstructions.pop(old, None)
                self._reviewed_obstructions.pop(old, None)
                continue
            return True
        return False

    def repeated_search(self, attempt, goal_id, frame, *, basis=None):
        """Suppress the same unproductive directional intention, not its safe prefix."""
        key = self._route(attempt), goal_id
        prior = self._stopped_searches.get(key)
        if prior is None:
            return False
        departure, landing, former, weight = prior
        if (basis is not None and former is not None and basis != former
                or local_material_changed(departure.evidence, attempt.evidence, landing.reason)
                or local_material_changed(landing.evidence,
                    self._evidence_for(frame, landing.attempt, landing.cell), landing.reason)):
            self._stopped_searches.pop(key, None)
            return False
        # Aging is a subjective search judgement only. It neither invents a
        # walk grant nor revives a proven failed physical segment.
        if (not landing.blocked and landing.reason in _FADING_SEARCH_REASONS
                and self._frame is frame and attempt.scope == self._scope
                and attempt.sequence == frame.sequence and frame.sequence > landing.sequence
                and self._move is not None and frame.observed_at >= landing.observed_at):
            return decayed_weight(weight, frame.observed_at - landing.observed_at,
                                  half_life_ms=OBSERVED_HALF_LIFE_MS) > .5
        return True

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
        return (attempt.scope, attempt.cell, attempt.heading) if attempt.local_destination is None else (
            attempt.scope, attempt.cell, attempt.heading, attempt.local_destination)

    def visited(self, attempt):
        return self._route(attempt) in self._visited

    @property
    def coverage_marker(self):
        # Not a visibility guarantee; only an unchanged bounded observation
        # footprint can support a conclusion of no new exploration progress.
        return None if self._full else self._coverage_revision

    def expected_gain(self, attempt):
        return self._unknown(attempt.cell, attempt.heading)

    def current_obstructions(self, frame):
        """Only records supported by the current local observation."""
        if self._scope is None or self._frame is not frame or frame is None:
            return ()
        cell = _observed_position(frame)
        if cell is None or frame.body_change is not None:
            return ()
        evidence = {}
        records = []
        for key, record in self._obstructions.items():
            if key.scope != self._scope or key.cell != cell:
                continue
            direction = key.heading, key.control, key.local_destination is not None
            if direction not in evidence:
                evidence[direction] = self._evidence_for(frame, key, cell)
            if not local_material_changed(key.evidence, evidence[direction], record.reason):
                records.append(record)
        return tuple(records)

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

    def finish_move(self, attempt, frame, *, blocked, uncertain=False, reason=None, goal_ids=(), purpose_bases=()):
        if attempt.scope != self._scope:
            return
        if not blocked and not uncertain:
            self._remember_attempt(self._visited, self._route(attempt))
            if attempt.local_destination is not None and frame is not None and _observed_position(frame) == attempt.local_destination:
                # The reverse direction is familiar too, but remains an
                # available backtrack if it is independently qualified.
                reverse = FrontierAttempt(attempt.scope, attempt.local_destination,
                    tuple(-v for v in attempt.heading), attempt.control, attempt.evidence,
                    local_destination=attempt.cell)
                self._remember_attempt(self._visited, self._route(reverse))
            for goal_id in goal_ids:
                self._stopped_searches.pop((self._route(attempt), goal_id), None)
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
                        self._evidence_for(frame, attempt, cell), frame.sequence,
                        local_destination=attempt.local_destination)
        # A witnessed displacement is not an impossible departure. A
        # confirmed physical barrier suppresses only the stopped segment;
        # a settled uncertain stop suppresses its actual tried purposes.
        # Without an attributable landing/purpose, keep the conservative
        # original-attempt guard. No current grant or authority is invented.
        if landing is None:
            remember_recent(history, self._route(attempt), attempt, _CAP)
        if landing is not None:
            scoped = not blocked and bool(goal_ids)
            if not scoped:
                remember_recent(history, self._route(landing), landing, _CAP)
            if landing not in self._obstructions and len(self._obstructions) >= _CAP:
                self._obstructions.pop(next(iter(self._obstructions)))
            record = StoppedRouteFact(landing, reason, frame.sequence, frame.observed_at, blocked)
            self._obstructions[landing] = record
            bases = dict(purpose_bases)
            for goal_id in dict.fromkeys(goal_ids):
                # Same-cell failures use the terminal evidence rather than
                # pre-action evidence, which might have changed in-flight.
                departure = landing if self._route(attempt) == self._route(landing) else attempt
                self._remember_search_stop(departure, record, goal_id, bases.get(goal_id))
                if scoped and departure is not landing:
                    self._remember_search_stop(landing, record, goal_id, bases.get(goal_id))

    def _remember_search_stop(self, departure, record, goal_id, basis):
        key = self._route(departure), goal_id
        weight = 1.
        prior = self._stopped_searches.get(key)
        if prior is not None:
            old_departure, old, former, old_weight = prior
            if record.sequence <= old.sequence or record.observed_at < old.observed_at:
                return
            if (not record.blocked and not old.blocked and record.reason == old.reason
                    and record.reason in _FADING_SEARCH_REASONS and basis == former
                    and self._route(record.attempt) == self._route(old.attempt)
                    and not local_material_changed(old_departure.evidence, departure.evidence, record.reason)
                    and not local_material_changed(old.evidence, record.evidence, record.reason)):
                weight = min(8., 1. + decayed_weight(old_weight,
                    record.observed_at - old.observed_at, half_life_ms=OBSERVED_HALF_LIFE_MS))
        remember_recent(self._stopped_searches, key, (departure, record, basis, weight), _CAP)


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
        self.seen = {}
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
        new = facts - self.seen.keys()
        # Present facts stay together. Capacity alone never creates a
        # stimulus and repeating this same observation is not progress.
        for fact in sorted(facts, key=repr):
            remember_recent(self.seen, fact, None, 512)
        if new:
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
