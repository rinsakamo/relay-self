"""One bounded terrain-change proposal; no route promise or physical authority."""
import re
from dataclasses import dataclass, field

from .walk import MoveIntentDirection

MAX_TERRAIN_DIGS = 8  # Adjacent cardinal feet/head, one exact target per cell.
MAX_TERRAIN_CHOICES = 16  # Preserve DIG and PLACE opportunities.
PROMPT_TERRAIN_CHOICES = 4  # Existing compact one-step QUESTION alias count.


@dataclass(frozen=True)
class RouteObstruction:
    scope: tuple[str, int]
    cell: tuple[int, int, int]
    sequence: int
    # Legacy no-lane observations have no particular attempted heading.
    reason: str = field(default="NO_ROUTE", kw_only=True)
    heading: tuple[int, int] | None = field(default=None, kw_only=True)
    next_walk: str = field(default="NO_LANE", kw_only=True)
    observed_at: int | None = field(default=None, kw_only=True)
    # A current bounded directional report is not an attempted edge or grant.
    directions: tuple[MoveIntentDirection, ...] = field(default=(), kw_only=True)

    @property
    def meaning(self):
        """An episode identity, never a current physical grant or witness."""
        basis = self.scope, self.cell, self.heading, self.reason
        return (*basis, tuple(row.meaning for row in self.directions)) if self.directions else basis

    def view(self):
        result = dict(reason=self.reason, next_walk=self.next_walk, observed_sequence=self.sequence,
                      cell=self.cell, scope=self.scope)
        if self.heading is not None:
            result["heading_xz"] = self.heading
        if self.observed_at is not None:
            result["observed_at"] = self.observed_at
        if self.directions:
            result["directions"] = [
                dict(direction=row.control, qualification=row.status, reason=row.reason)
                for row in self.directions
            ]
        return result


@dataclass(frozen=True)
class ShelterGeometry:
    """Observed local geometry, not a shelter verdict or movement authority."""

    scope: tuple[str, int]
    anchor: tuple[int, int, int]
    floor: bool | None
    headroom: bool | None
    cover: bool | None
    connected: tuple
    boundary: tuple
    fixtures: tuple

    @classmethod
    def decode(cls, raw):
        if not isinstance(raw, dict) or set(raw) != {
            "level", "epoch", "anchor", "floor", "headroom", "cover",
            "connected", "boundary", "fixtures",
        }:
            raise ValueError("invalid shelter geometry")
        level, epoch = raw["level"], raw["epoch"]
        if (type(level) is not str or not re.fullmatch(r"[a-z0-9_.:/-]{1,128}", level)
                or type(epoch) is not int or not 0 < epoch < 2**53):
            raise ValueError("invalid shelter scope")
        def cell(v):
            if (type(v) is not list or len(v) != 3 or any(type(x) is not int for x in v)
                    or any(abs(x) > lim for x, lim in zip(v, (29999984, 2048, 29999984), strict=True))):
                raise ValueError("invalid shelter cell")
            return tuple(v)
        anchor = cell(raw["anchor"])
        def nearby(v):
            q = cell(v)
            if max(abs(q[0]-anchor[0]), abs(q[2]-anchor[2])) > 3 or not -1 <= q[1]-anchor[1] <= 4:
                raise ValueError("unbounded shelter cell")
            return q
        if any(raw[k] is not None and type(raw[k]) is not bool for k in ("floor", "headroom", "cover")):
            raise ValueError("invalid shelter observation")
        def rows(key, limit):
            v = raw[key]
            if type(v) is not list or len(v) > limit:
                raise ValueError("shelter bounds")
            return v
        connected = tuple(nearby(v) for v in rows("connected",25))
        direction = {"north","south","west","east"}
        boundary, fixtures = [], []
        for row in rows("boundary",100):
            if (type(row) is not dict or set(row) != {"cell","direction","state"}
                    or row["direction"] not in direction
                    or row["state"] not in {"SOLID","OPEN","UNKNOWN","EDGE"}):
                raise ValueError("invalid shelter boundary")
            boundary.append((nearby(row["cell"]),row["direction"],row["state"]))
        for row in rows("fixtures",80):
            if (type(row) is not dict or set(row) != {"cell","kind","block"}
                    or row["kind"] not in {"bed","container","workstation","furnace"}
                    or type(row["block"]) is not str or not re.fullmatch(r"[a-z0-9_]{1,64}",row["block"])):
                raise ValueError("invalid shelter fixture")
            fixtures.append((nearby(row["cell"]),row["kind"],row["block"]))
        if any(len(set(v)) != len(v) for v in (connected,boundary,fixtures)):
            raise ValueError("duplicate shelter evidence")
        if connected and (anchor not in connected or raw["floor"] is not True or raw["headroom"] is not True):
            raise ValueError("unconfirmed shelter interior")
        return cls((level,epoch),anchor,raw["floor"],raw["headroom"],raw["cover"],
                   tuple(sorted(connected)),tuple(sorted(boundary)),tuple(sorted(fixtures)))

    @property
    def incomplete(self):
        return (self.floor is True and self.headroom is True and
                (self.cover is False or any(s == "OPEN" for _,_,s in self.boundary)))

    def view(self):
        # Compact bounded observation; never report unknown as completed.
        from collections import Counter
        return dict(anchor=list(self.anchor), floor=self.floor, headroom=self.headroom,
                    cover=self.cover, interior_cells=len(self.connected),
                    boundary=dict(Counter(s for _,_,s in self.boundary)),
                    fixtures=sorted({kind for _,kind,_ in self.fixtures}),
                    completion="UNVERIFIED")


@dataclass(frozen=True)
class ShelterReview(RouteObstruction):
    geometry: ShelterGeometry | None = None

    def view(self):
        return dict(reason="LIVING_SPACE_REVIEW", scope=self.scope,
                    observed_geometry=self.geometry.view())




@dataclass(frozen=True)
class TerrainChoice:
    operation: str
    target: str
    cell: tuple[int, int, int]
    block: str
    obstruction: RouteObstruction

    def view(self):
        view = dict(basis="CURRENT_SHELTER_GEOMETRY" if isinstance(self.obstruction, ShelterReview) else "CURRENT_ROUTE_OBSTRUCTION", operation=self.operation,
                    cell=self.cell, block=self.block, desired="AIR" if self.operation == "DIG" else "SUPPORT",
                    route_after="UNVERIFIED")
        if isinstance(self.obstruction, ShelterReview):
            g = self.obstruction.geometry
            if g is not None:
                view["relative_to_anchor"] = [a-b for a,b in zip(self.cell,g.anchor,strict=True)]
                offsets = {"east": (1,0), "west": (-1,0), "north": (0,-1), "south": (0,1)}
                faces = []
                for point, direction, state in g.boundary:
                    dx, dz = offsets[direction]
                    if self.cell[0] == point[0]+dx and self.cell[2] == point[2]+dz:
                        if self.cell[1] in (point[1], point[1]+1):
                            faces.append([list(point), direction, state])
                if faces:
                    view["observed_boundary_faces"] = faces[:4]
        return view

def diverse_shelter_choices(choices, limit):
    """Round-robin physical operation / height buckets, then distinct cells.

    This does not guess a preferred edit or a completed house. It keeps a
    bounded alias window from being filled by variants of one nearby cell.
    """
    from collections import defaultdict, deque
    buckets = defaultdict(deque)
    seen = set()
    for choice in choices:
        key = choice.operation, choice.cell
        if key in seen:
            continue
        seen.add(key)
        buckets[(choice.operation, choice.cell[1])].append(choice)
    groups = tuple(buckets.values())
    selected = []
    while len(selected) < limit and any(groups):
        for group in groups:
            if group:
                selected.append(group.popleft())
                if len(selected) == limit:
                    break
    return tuple(selected)
