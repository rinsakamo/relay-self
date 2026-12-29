"""Finite retained observation coverage is not the end of exploration."""
from dataclasses import replace

from relay_v02.area_exploration import AreaExploration
from relay_v02.observations import ObservedObjects
from relay_v02.perception import Frame, State
from relay_v02.walk import FRONTIER_DISTANCE, FrontierDirection, WalkView

_SCOPE = ("minecraft:overworld", 1)
_DIRECTIONS = (
    FrontierDirection("forward", (0., 1.)),
    FrontierDirection("left", (1., 0.)),
    FrontierDirection("back", (0., -1.)),
    FrontierDirection("right", (-1., 0.)),
)


def frame(sequence, *, x=0, z=0, walk=True, scope=_SCOPE, session="run"):
    return Frame("self", session, sequence, sequence * 10,
                 (State("PositionX", x), State("PositionY", 64), State("PositionZ", z)),
                 observed_objects=ObservedObjects(*scope, (), ()),
                 walk=WalkView("forward", origin_xz=(x + .5, z + .5),
                               direction_xz=(0., 1.), frontiers=_DIRECTIONS,
                               frontiers_checked=True) if walk else None)


def known_carpet(area):
    seq = 0
    # Actual synthetic body observations: enough to cover every ordinary
    # 16-block horizon and asymmetrically far more than that on some rays.
    for x in range(-48, 33, 16):
        for z in range(-32, 33, 16):
            seq += 1
            area.observe(frame(seq, x=x, z=z, walk=False), 1, track_location=True)
    current = frame(seq + 1)
    area.observe(current, 1, track_location=True)
    return current


def by_heading(area, current):
    return {attempt.heading: attempt for attempt in area.move_attempts(current)}


def test_distant_boundary_retains_interest_without_immediate_gain():
    area = AreaExploration()
    current = known_carpet(area)
    attempts = by_heading(area, current)
    assert len(attempts) == 4
    assert len(area._normal) < 8192 and not area._full
    assert all(area.expected_gain(a) == 0 for a in attempts.values())
    # The old has_unexamined_area calculation returned False here.
    assert area.has_unexamined_area()
    distances = {heading: area.boundary_distance(a) for heading, a in attempts.items()}
    assert distances == {
        (0, 1000): 3 * FRONTIER_DISTANCE,
        (1000, 0): 3 * FRONTIER_DISTANCE,
        (0, -1000): 3 * FRONTIER_DISTANCE,
        (-1000, 0): 4 * FRONTIER_DISTANCE,
    }
    # Advancing the current observation clock alone cannot create new
    # coverage or change direction preference.
    later = frame(current.sequence + 1)
    area.observe(later, 1, track_location=True)
    assert distances == {h: area.boundary_distance(a)
                         for h, a in by_heading(area, later).items()}


def test_coverage_change_invalidates_boundary_cache():
    area = AreaExploration()
    current = known_carpet(area)
    east = by_heading(area, current)[(1000, 0)]
    assert area.boundary_distance(east) == 48
    far = frame(current.sequence + 1, x=48, walk=False)
    area.observe(far, 1, track_location=True)
    assert not area._boundary_cache
    origin = frame(far.sequence + 1)
    area.observe(origin, 1, track_location=True)
    assert area.boundary_distance(by_heading(area, origin)[(1000, 0)]) == 64


def test_remote_boundary_does_not_grant_new_move_or_reopen_blockage():
    area = AreaExploration()
    current = known_carpet(area)
    attempts = by_heading(area, current)
    east = attempts[(1000, 0)]
    assert area.boundary_distance(east) == 48
    area.finish_move(east, frame(current.sequence + 1, walk=False), blocked=True,
                     reason="FOOT_CLEARANCE")
    no_walk = frame(current.sequence + 2, walk=False)
    area.observe(no_walk, 1, track_location=True)
    assert area.has_unexamined_area()
    assert not area.move_attempts(no_walk)
    available = frame(no_walk.sequence + 1)
    area.observe(available, 1, track_location=True)
    assert area.has_unexamined_area()
    assert set(by_heading(area, available)) == set(attempts) - {(1000, 0)}
    # Physical stop history must not be affected by calculating outer distances.
    for _ in range(20):
        assert all(area.boundary_distance(a) is not None
                   for a in area.move_attempts(available))
    assert set(by_heading(area, available)) == set(attempts) - {(1000, 0)}


def test_uncertain_route_suppression_uses_existing_goal_evidence_not_boundary():
    area = AreaExploration()
    current = known_carpet(area)
    east = by_heading(area, current)[(1000, 0)]
    area.finish_move(east, frame(current.sequence + 1, walk=False),
                     blocked=False, uncertain=True, reason="PLAN_NO_PROGRESS",
                     goal_ids=("explore",))
    current = frame(current.sequence + 2)
    area.observe(current, 1, track_location=True)
    east = by_heading(area, current)[(1000, 0)]
    assert area.boundary_distance(east) == 48
    assert area.repeated_search(east, "explore", current)
    assert not area.repeated_search(east, "resource", current)


def test_scope_reset_and_unavailable_coverage_produce_no_old_boundary(monkeypatch):
    import relay_v02.area_exploration as module

    area = AreaExploration()
    current = known_carpet(area)
    old = by_heading(area, current)[(1000, 0)]
    assert area.boundary_distance(old) == 48
    changed = frame(current.sequence + 1, scope=("minecraft:nether", 1))
    area.observe(changed, 1, track_location=True)
    assert area.boundary_distance(old) is None
    now = by_heading(area, changed)[(1000, 0)]
    assert area.boundary_distance(now) == 16
    absent = replace(frame(changed.sequence + 1, walk=False,
                           scope=("minecraft:nether", 1)), percepts=())
    area.observe(absent, 1, track_location=True)
    assert area.has_unexamined_area()  # A dropped pose sample does not end the motive.
    assert area.boundary_distance(now) is None
    assert not area.move_attempts(absent)
    # A new body/session without known location must establish its own scope.
    new_body = replace(frame(absent.sequence + 1, walk=False, session="new"), percepts=())
    area.observe(new_body, 2, track_location=True)
    assert not area.has_unexamined_area()
    assert area.boundary_distance(now) is None
    # Existing resource-bound full state remains conservative while a
    # current physical grant is still recorded independently.
    monkeypatch.setattr(module, "_CAP", 2)
    capped = AreaExploration()
    current = frame(1)
    capped.observe(current, 1, track_location=True)
    attempts = capped.move_attempts(current)
    assert capped._full and not capped.has_unexamined_area()
    assert len(attempts) == 4
    assert all(capped.boundary_distance(a) is None for a in attempts)


def test_rotated_heading_uses_same_nominal_distance_and_invalid_heading_is_unknown():
    from math import sqrt

    area = AreaExploration()
    current = known_carpet(area)
    v = sqrt(.5)
    rotated = replace(frame(current.sequence + 1), walk=WalkView(
        "forward", origin_xz=(.5, .5), direction_xz=(v, v),
        frontiers=(FrontierDirection("forward", (v, v)),),
        frontiers_checked=True))
    area.observe(rotated, 1, track_location=True)
    attempt, = area.move_attempts(rotated)
    assert area.expected_gain(attempt) == 0
    assert area.boundary_distance(attempt) in (32, 48, 64)
    assert area.boundary_distance(replace(attempt, heading=(0, 0))) is None


def test_qualified_local_step_is_distinct_from_long_failure_and_reopens_on_related_fact():
    from relay_v02.observations import ObservedBlock
    from relay_v02.walk import WalkDestination

    area = AreaExploration()
    current = known_carpet(area)
    seq = current.sequence + 1

    def local(seq, material='stone', remote='stone', x=1):
        dest = WalkDestination(seq, x, 64, 0, 'nearby', 'step')
        f = replace(frame(seq), observed_objects=ObservedObjects(*_SCOPE, (
            ObservedBlock(1, 63, 0, material), ObservedBlock(5, 63, 0, remote)), ()),
            walk=WalkView('forward', origin_xz=(.5,.5), direction_xz=(0.,1.),
                          frontiers_checked=True, route_only=True, destination=dest,
                          fixed_destinations=(dest,)))
        area.observe(f,1,track_location=True)
        return f, dest

    # Keep the settled long-route failure separate from the upcoming local offer.
    long = by_heading(area,current)[(1000,0)]
    area.finish_move(long,None,blocked=True,reason='FOOT_CLEARANCE')
    f,dest=local(seq+1)
    short=area.local_step_attempt(f,dest)
    assert short is not None and short.local_destination == dest.cell
    area.finish_move(short,None,blocked=True,reason='FOOT_CLEARANCE')
    for i in range(100):
        f,dest=local(seq+2+i,remote='dirt')
        assert area.local_step_attempt(f,dest) is None
    f,dest=local(seq+102,material='dirt',remote='dirt')
    assert area.local_step_attempt(f,dest) is not None
