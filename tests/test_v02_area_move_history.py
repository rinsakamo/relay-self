from dataclasses import replace

from relay_v02.area_exploration import AreaExploration
from relay_v02.observations import (
    EnvironmentCell,
    EnvironmentFeature,
    ObservedBlock,
    ObservedObjects,
)
from relay_v02.perception import Frame, NearbySubject, State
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


def test_long_traversal_retires_coverage_without_permanent_halt():
    area = AreaExploration()
    for seq in range(1, 67):
        attempt = offer(area, frame(seq, z=(seq-1)*16))
        assert attempt and area.expected_gain(attempt) > 0
        assert area.has_unexamined_area()
        marker = area.coverage_marker
        area.finish_move(attempt, frame(seq+1, z=(seq-1)*16+16, walk=False), blocked=False)
        assert len(area._normal) <= 8192 and not area._full
    current = frame(67, z=1040)
    attempt = offer(area, current)
    assert area.expected_gain(attempt) > 0
    for seq in range(68, 550):
        again = offer(area, frame(seq, z=1040))
        assert again == attempt and area.coverage_marker == marker
    area.finish_move(attempt, None, blocked=True)
    assert all(offer(area, frame(seq, z=1040)) is None for seq in range(550, 570))



def test_unrelated_kind_and_off_route_geometry_do_not_reopen_failed_direction():
    scope = ("minecraft:overworld", 1)

    def current(seq, *, extra=(), kinds=(), subjects=()):
        return replace(
            frame(seq, z=6),
            observed_objects=ObservedObjects(*scope, (), (), adjacent_walls=(
                ObservedBlock(0, 64, 7, "stone"), *extra)),
            observed_entity_kinds=kinds,
            nearby_subjects=subjects, nearby_subjects_complete=True,
            nearby_subjects_range=16., subject_origin=(0., 64., 6.), subject_scope=scope,
        )

    area = AreaExploration()
    attempt = offer(area, current(1))
    area.finish_move(attempt, current(2), blocked=True, reason="SUPPORT")
    assert offer(area, current(3)) is None
    record, = area.new_obstructions(area._frame)
    assert area.review_obstruction(record)
    pig = NearbySubject(1, 1, "pig", (10., 0., 0.), False)
    assert offer(area, current(4, kinds=("pig",), subjects=(pig,))) is None
    assert area.current_obstructions(area._frame) == (record,)
    assert not area.new_obstructions(area._frame)
    assert offer(area, current(5, extra=(ObservedBlock(8, 64, 6, "dirt"),))) is None
    # Entity presence is not a change to the observed support failure.
    near = replace(pig, relative_position=(0., 0., 1.))
    assert offer(area, current(6, kinds=("pig",), subjects=(near,))) is None
    assert area.current_obstructions(area._frame) == (record,)


def test_route_local_subject_displacement_reopens_but_jitter_does_not():
    scope = ("minecraft:overworld", 1)
    pig = NearbySubject(1, 1, "pig", (0.2, 0., 1.2), False)

    def current(seq, subject):
        return replace(
            frame(seq, z=6),
            observed_objects=ObservedObjects(*scope, (), (), adjacent_walls=(
                ObservedBlock(0, 64, 7, "stone"),)),
            nearby_subjects=(subject,), nearby_subjects_complete=True,
            nearby_subjects_range=16., subject_origin=(0., 64., 6.), subject_scope=scope,
            observed_entity_kinds=("pig",),
        )

    area = AreaExploration()
    attempt = offer(area, current(1, pig))
    area.finish_move(attempt, current(2, pig), blocked=True, reason="ENTITY_OCCUPIED")
    jitter = replace(pig, relative_position=(0.3, 0., 1.3))
    assert offer(area, current(3, jitter)) is None
    away = replace(pig, relative_position=(6., 0., 1.))
    assert offer(area, current(4, away))



def test_stopped_search_keeps_safe_prefix_for_other_purposes_and_reopens_on_positive_change():
    scope = ("minecraft:overworld", 1)
    def observed(seq, z, material=None):
        blocks = () if material is None else (ObservedBlock(0, 64, 2, material),)
        return replace(frame(seq, z=z), observed_objects=ObservedObjects(
            *scope, (), (), adjacent_walls=blocks))

    area = AreaExploration()
    first = offer(area, observed(1, 0, "stone"))
    area.finish_move(first, observed(2, 1, "stone"), blocked=True,
                     reason="FOOT_CLEARANCE", goal_ids=("explore", "reserve"))
    for seq in range(3, 103):
        current = observed(seq, 0, None if seq % 2 else "stone")
        attempt = offer(area, current)
        assert attempt  # The safe initial grant is not physically disabled.
        assert area.repeated_search(attempt, "explore", current)
        assert area.repeated_search(attempt, "reserve", current)
        assert not area.repeated_search(attempt, "retreat", current)
    current = observed(104, 0, "air")
    attempt = offer(area, current)
    assert attempt and not area.repeated_search(attempt, "explore", current)
    # Fresh epoch grants are never affected by the old body.
    new = observed(105, 0, "stone")
    attempt = offer(area, new, epoch=2)
    assert attempt and not area.repeated_search(attempt, "reserve", new)



def test_correlated_edit_retires_only_matching_route_even_without_current_walk():
    scope = ("minecraft:overworld", 1)
    wall = (0, 64, 2)

    def observed(seq, z=0, *, material=None, walk=True, proof=None):
        blocks = () if material is None else (ObservedBlock(*wall, material),)
        return replace(frame(seq, z=z, walk=walk), observed_objects=ObservedObjects(
            *scope, (), (), adjacent_walls=blocks), terrain_readback=proof)

    area = AreaExploration()
    first = offer(area, observed(1, material="stone"))
    area.finish_move(first, observed(2, 1, material="stone"), blocked=True,
                     reason="FOOT_CLEARANCE", goal_ids=("explore",))
    assert offer(area, observed(3, 1)) is None  # Missing current block is not removal.
    record, = area.new_obstructions(area._frame)
    assert area.review_obstruction(record)
    for seq, proof in enumerate((
            EnvironmentCell(*scope, 5, 64, 2, "air"),
            EnvironmentCell(*scope, *wall, "stone"),
            EnvironmentCell("minecraft:nether", 1, *wall, "air")), 4):
        area.observe(observed(seq, 1, walk=False, proof=proof), 1, track_location=True)
        assert area.current_obstructions(area._frame) == (record,)
    # One accepted correlated readback while the writer has no walk grant.
    area.observe(observed(7, 1, walk=False, proof=EnvironmentCell(*scope, *wall, "air")),
                 1, track_location=True)
    assert not area.current_obstructions(area._frame)
    assert not area._reviewed_obstructions
    assert offer(area, observed(8, 1))  # Only a later, real current grant reopens MOVE.
    current = observed(9)
    again = offer(area, current)
    assert again and not area.repeated_search(again, "explore", current)


def test_settled_uncertain_search_is_not_a_motive_independent_physical_barrier():
    area = AreaExploration()
    first = offer(area, frame(1))
    area.finish_move(first, frame(2, z=3, walk=False), blocked=False, uncertain=True,
                     reason="PLAN_NO_PROGRESS", goal_ids=("explore", "reserve"))
    for seq in range(3, 103):
        current = frame(seq, z=3)
        attempt = offer(area, current)
        assert attempt  # Positive Body grant survives an inconclusive plan.
        assert area.repeated_search(attempt, "explore", current)
        assert area.repeated_search(attempt, "reserve", current)
        assert not area.repeated_search(attempt, "retreat", current)
    record, = area.current_obstructions(area._frame)
    assert not record.blocked and not area._blocked and not area._uncertain
    assert area.review_obstruction(record)
    current = frame(103)
    attempt = offer(area, current)
    assert area.repeated_search(attempt, "explore", current)  # Safe prefix, but same failed tactic.
    current = frame(104, z=3, features=(EnvironmentFeature("height_change", "front", 2),))
    attempt = offer(area, current)
    assert not area.repeated_search(attempt, "explore", current)
    assert not area.current_obstructions(current)


def test_same_cell_uncertain_guard_preserves_terminal_evidence_and_new_goal():
    area = AreaExploration()
    first = offer(area, frame(1))
    observed = (EnvironmentFeature("height_change", "front", 2),)
    area.finish_move(first, frame(2, features=observed, walk=False), blocked=False,
                     uncertain=True, reason="PLAN_NO_PROGRESS", goal_ids=("explore",))
    current = frame(3, features=observed)
    attempt = offer(area, current)
    assert area.repeated_search(attempt, "explore", current)
    assert not area.repeated_search(attempt, "resource", current)
    # Real physical obstruction is not reopened by a different purpose.
    area.finish_move(attempt, frame(4, features=observed, walk=False), blocked=True,
                     reason="FOOT_CLEARANCE", goal_ids=("resource",))
    assert offer(area, frame(5, features=observed)) is None


def test_uncertain_unmatched_landing_does_not_infer_alternate_authority():
    area = AreaExploration()
    first = offer(area, frame(1))
    area.finish_move(first, None, blocked=False, uncertain=True,
                     reason="POSE_UNCONFIRMED", goal_ids=("explore",))
    assert offer(area, frame(2)) is None
    assert not area.current_obstructions(area._frame)


def test_uncertain_search_fades_with_positive_current_grant_but_not_physical_block():
    area = AreaExploration()
    first = offer(area, frame(1))
    terminal = frame(2, walk=False)
    area.finish_move(first, terminal, blocked=False, uncertain=True,
                     reason="PLAN_NO_PROGRESS", goal_ids=("explore",))
    current = replace(frame(3), observed_at=60_019)
    attempt = offer(area, current)
    assert area.repeated_search(attempt, "explore", current)
    current = replace(frame(4), observed_at=60_020)
    attempt = offer(area, current)
    assert not area.repeated_search(attempt, "explore", current)
    ended = replace(frame(5, walk=False), observed_at=60_030)
    area.finish_move(attempt, ended, blocked=False, uncertain=True,
                     reason="PLAN_NO_PROGRESS", goal_ids=("explore",))
    # The second independent refusal reinforces the remaining judgement.
    current = replace(frame(6), observed_at=120_030)
    attempt = offer(area, current)
    assert area.repeated_search(attempt, "explore", current)
    current = replace(frame(7), observed_at=180_030)
    attempt = offer(area, current)
    assert not area.repeated_search(attempt, "explore", current)
    area.finish_move(attempt, replace(frame(8, walk=False), observed_at=180_040),
                     blocked=True, reason="FOOT_CLEARANCE", goal_ids=("explore",))
    assert offer(area, replace(frame(9), observed_at=1_000_000)) is None
