from dataclasses import replace

from relay_v02.area_exploration import AreaExploration
from relay_v02.observations import EnvironmentFeature, ObservedBlock, ObservedObjects
from relay_v02.perception import Frame, State
from relay_v02.walk import WalkView


def frame(sequence, *, z=0, features=(), session="run", walk=True):
    return Frame("self", session, sequence, sequence * 10,
                 (State("PositionX", 0), State("PositionY", 64), State("PositionZ", z)),
                 environment_features=features,
                 walk=WalkView("forward", origin_xz=(0., float(z)), direction_xz=(0., 1.)) if walk else None)


def offer(area, current, epoch=1):
    area.observe(current, epoch, track_location=True)
    return area.move_attempt(current)


def test_arrived_preserves_candidate_and_ranking_history():
    area = AreaExploration()
    first = offer(area, frame(1))
    assert first and not area.visited(first)
    area.finish_move(first, frame(2, z=16, walk=False), blocked=False)
    returned = offer(area, frame(3))
    assert returned == first and area.visited(returned)
    assert offer(area, frame(4, z=3)) and not area.visited(area.move_attempt(area._frame))


def test_proven_partial_failure_suppresses_only_landing_until_evidence_changes():
    area = AreaExploration()
    first = offer(area, frame(1))
    area.finish_move(first, frame(2, z=3, walk=False), blocked=True)
    assert offer(area, frame(3, z=3)) is None
    assert offer(area, frame(4)) == first
    assert offer(area, frame(5, z=3, features=(EnvironmentFeature("height_change", "front", 2),)))
    assert not area.visited(first)


def test_uncertain_outcome_is_not_success_or_proven_blockage():
    area = AreaExploration()
    first = offer(area, frame(1))
    area.finish_move(first, frame(2, z=3, walk=False), blocked=False, uncertain=True)
    assert not area.visited(first)
    assert first not in area._uncertain and not area._blocked
    assert offer(area, frame(3)) == first
    assert offer(area, frame(4, z=3)) is None
    assert offer(area, frame(5, session="new"))
    assert not area._uncertain


def test_cap_never_denies_current_unfailed_grant(monkeypatch):
    import relay_v02.area_exploration as module
    monkeypatch.setattr(module, "_CAP", 2)
    area = AreaExploration()
    for seq in range(1, 4):
        attempt = offer(area, frame(seq, z=seq))
        assert attempt
        area.finish_move(attempt, frame(seq, z=seq, walk=False), blocked=False)
    assert len(area._visited) == 2 and area._full
    attempt = offer(area, frame(4))
    assert attempt
    area.finish_move(attempt, None, blocked=True)
    assert offer(area, frame(5)) is None
    assert offer(area, frame(6, z=20))
    assert offer(area, frame(7), epoch=2)


def test_uncertain_without_displacement_or_exact_landing_does_not_retry_same_attempt():
    area = AreaExploration()
    first = offer(area, frame(1))
    area.finish_move(first, frame(2, walk=False), blocked=False, uncertain=True)
    assert offer(area, frame(3)) is None
    changed = offer(area, frame(4, features=(EnvironmentFeature("height_change", "front", 2),)))
    assert changed
    area.finish_move(changed, None, blocked=False, uncertain=True)
    assert offer(area, frame(5, features=(EnvironmentFeature("height_change", "front", 2),))) is None



def test_blocked_stop_review_once_and_resume_safe_prefix():
    area = AreaExploration()
    first = offer(area, frame(1))
    area.finish_move(first, frame(2, z=6, walk=False), blocked=True,
                     reason="FOOT_CLEARANCE")
    assert offer(area, frame(3)) == first
    assert not area.new_obstructions(area._frame)
    assert offer(area, frame(4, z=6)) is None
    record, = area.new_obstructions(area._frame)
    assert record.cell == (0, 64, 6) and record.heading == (0, 1000)
    assert record.sequence == 2 and record.reason == "FOOT_CLEARANCE"
    assert record.blocked and record.scope == first.scope
    assert area.review_obstruction(record)
    for seq in range(5, 483):
        assert offer(area, frame(seq, z=6)) is None
        assert area.current_obstructions(area._frame)
        assert not area.new_obstructions(area._frame)
    changed = frame(483, z=6, features=(EnvironmentFeature("height_change", "front", 2),))
    assert offer(area, changed)
    assert not area.current_obstructions(changed)
    assert not area.review_obstruction(record)


def test_no_matched_landing_never_creates_obstacle_location():
    for ended in (None, frame(2, z=6, session="other"), frame(1, z=6)):
        area = AreaExploration()
        attempt = offer(area, frame(1))
        area.finish_move(attempt, ended, blocked=True)
        assert offer(area, frame(3)) is None
        assert not area.new_obstructions(area._frame)
        assert offer(area, frame(4, z=6))
    # The old body's completion cannot alter the new body's history.
    area = AreaExploration()
    attempt = offer(area, frame(1))
    assert offer(area, frame(2), epoch=2)
    area.finish_move(attempt, frame(3, z=6), blocked=True)
    assert offer(area, frame(4, z=6), epoch=2)


def test_adjacent_wall_observation_change_reopens_only_current_evidence():
    def wall_frame(seq, material):
        return replace(frame(seq, z=6), observed_objects=ObservedObjects(
            "minecraft:overworld", 1, (), (), adjacent_walls=(
                ObservedBlock(0, 64, 7, material),)))
    area = AreaExploration()
    attempt = offer(area, wall_frame(1, "dirt"))
    area.finish_move(attempt, wall_frame(2, "dirt"), blocked=True,
                     reason="FOOT_CLEARANCE")
    assert offer(area, wall_frame(3, "dirt")) is None
    assert area.current_obstructions(area._frame)
    assert offer(area, wall_frame(4, "stone"))
    assert not area.current_obstructions(area._frame)
