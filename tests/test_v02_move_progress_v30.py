"""V30: one settled MOVE is not just an arrival bit; no new physical authority."""
import asyncio
from dataclasses import replace

import pytest

from relay_v02.failure_review import FailureReview, Strategy
from relay_v02.memory import memory
from relay_v02.move_evaluation import matched_move_frames, move_evaluation
from relay_v02.observations import ObservedBlock, ObservedObjects
from relay_v02.plugins import Receipt
from relay_v02.reflex import Reflex
from relay_v02.storage import create
from test_v02_a2 import until
from test_v02_b1_stop import started
from test_v02_context_opportunity_gates import context
from test_v02_dream_experience_memory import SCOPE, event
from test_v02_move_evaluation import REF, Perception, Result, sample
from test_v02_move_intent_cognition import frame, publish, setup
from test_v02_reflex_evasion import AlwaysDefer, DamageBody

CASES = [
    ("PLAN_NO_PROGRESS", "DESTINATION_NO_PROGRESS", "ROUTE_UNCONFIRMED", False, False),
    ("CONTROL_NO_PROGRESS", "DESTINATION_NO_PROGRESS", "CONTROL_STALLED", False, True),
    ("SUPPORT", "DESTINATION_BLOCKED", "FOOTING_OR_FALL_RISK", False, False),
    ("FOOT_CLEARANCE", "DESTINATION_BLOCKED", "LOCAL_CLEARANCE", True, True),
    ("HEAD_CLEARANCE", "DESTINATION_BLOCKED", "LOCAL_CLEARANCE", True, True),
    ("JUMP_CLEARANCE", "DESTINATION_BLOCKED", "LOCAL_CLEARANCE", True, True),
    ("MODEL_UNSUPPORTED", "DESTINATION_BLOCKED", "BODY_MODE_UNSUPPORTED", False, False),
    ("TERRAIN_UNKNOWN", "DESTINATION_BLOCKED", "OBSERVATION_UNKNOWN", False, False),
    ("NO_ROUTE", "DESTINATION_BLOCKED", "ROUTE_UNCONFIRMED", False, False),
    ("ENTITY_OCCUPIED", "DESTINATION_BLOCKED", "LOCAL_CLEARANCE", True, True),
    ("DESCENT_ALIGNMENT", "DESTINATION_BLOCKED", "INTERRUPTED", False, False),
    ("TIME_LIMIT", "DESTINATION_BLOCKED", "BOUNDED", False, False),
]


@pytest.mark.parametrize("case", CASES)
@pytest.mark.parametrize("distance", [0, .04, .15, 1., 4.49, 14.31])
@pytest.mark.parametrize("matched", [False, True])
def test_same_result_physical_review_and_progress_matrix(case, distance, matched):
    cause, reason, kind, blocked, failed = case
    start = sample(2, "request:part:0:before", (0, 0, 0), (0, 1))
    after = sample(10, "request:part:0:next", (distance, 0, 0), (1, 2, 3))
    proof = matched_move_frames(start, after, 1, Perception(), 1) if matched else None
    result = Result(REF, "FAILED", reason, 1, {"after": 10, "move_stop_reason": cause},
                    settled_frame=after if matched else None, terminal_observed=matched, move_frames=proof)
    m = move_evaluation(result)
    assert not m["arrival"]
    assert m["physical_assessment"] == (kind if matched else "UNASSESSED")
    assert m["route_blocked"] is (matched and blocked)
    assert m["physical_failure"] is (matched and failed)
    assert m["partial_displacement"] is (matched and distance >= .05)
    assert m["displacement_blocks"] == (distance if matched else None)
    assert move_evaluation(replace(result, move_diagnostic=m)) is m
    book = FailureReview()
    s = Strategy("self", "session", 1, ("world", 1), "explore", "MOVE", ("frontier", "same"))
    assert book.complete(s, 10, "1", matched, "FAILED", reason, physical_failure=m["physical_failure"]) is None
    evidence = book.complete(s, 11, "2", matched, "FAILED", reason, physical_failure=m["physical_failure"])
    assert (evidence is not None) is (matched and failed)


@pytest.mark.parametrize("age", [0, 1, 50, 1000, 7499, 7500, 7501, 60000])
@pytest.mark.parametrize("gate", [False, True])
@pytest.mark.parametrize("changed", [False, True])
def test_defer_unconfirmed_choice_requires_current_changed_evidence(age, gate, changed):
    p, cap = setup()
    ctx = context(cap)
    publish(p, cap, replace(frame(1), observed_at=10_000))
    ctx.observe_body_opportunities(ctx.decision_choices)
    assert ctx.note_defer(ctx.deferred_offer(ctx.compile(4096)[1]))
    assert not ctx.presentable()
    ctx.observe_body_opportunities(ctx.decision_choices, refresh=True)
    ctx.block_reason = lambda operation: "PHYSICAL_AUTHORITY_HELD" if operation == "MOVE" and gate else None
    publish(p, cap, replace(frame(2, digest="b" if changed else "a"), observed_at=10_000+age))
    ctx.observe_body_opportunities(ctx.decision_choices)
    assert bool(ctx.presentable()) is (not gate and changed)
    # Requalification alone does not invent a physical grant.
    assert p.body_frame.walk is None
    assert not cap._move_intent_suppressed(p.body_frame.move_intent_directions[0])


def test_move_progress_stored_and_retrieved_by_actual_memory_without_coordinate_leak(tmp_path):
    e = event(outcome="FAILED", reason="DESTINATION_NO_PROGRESS",
              evidence={"after":10,"segments":1,"move_stop_reason":"PLAN_NO_PROGRESS",
                        "native_session":"native","pose_confirmed":True,"frontier":"frontier:55:right:16"})
    start = sample(2, "request:part:0:before", (0, 0, 0), (0, 1))
    after = sample(10, "request:part:0:next", (4.49, 0, 0), (1, 2))
    result = Result(REF,"FAILED","DESTINATION_NO_PROGRESS",1,e["payload"]["native_evidence"],
                    settled_frame=after,terminal_observed=True,move_frames=(start,after))
    e["payload"].update(before_sequence=1,after_sequence=10,move_evaluation=move_evaluation(result),
                        coverage_revision_gain=3)
    with memory(tmp_path,"self",seed={}) as db:
        db._store(e,SCOPE)
        result, = db.recent_experience(SCOPE, "view", ((SCOPE.session_id,e["event_id"]),))
        data = result.view()["movement_progress"]
        assert data["physical_assessment"] == "ROUTE_UNCONFIRMED"
        assert data["displacement_blocks"] == 4.49 and data["partial_displacement"] and data["coverage_revision_gain"] == 3
        assert not data["arrival"] and "departure_position" not in data and "settled_position" not in data
        dream, = db.dream_candidates("next",0)
        assert dict(dream.facts)["movement_progress"] == data


@pytest.mark.parametrize("denial", ["REFLEX_OBSTRUCTED","REFLEX_KNOWN_HAZARD","REFLEX_FALL_RISK","REFLEX_MIXED_BLOCKED"])
def test_reflex_repeated_physical_denial_is_not_redispatched_and_new_bearing_requalifies(tmp_path, denial):
    class Body(DamageBody):
        async def operate_reflex_retreat(self, direction, ref, still_current):
            assert still_current()
            self.calls.append(("EVADE_INTENT", direction))
            return Receipt(ref, None, denial)

    async def run():
        world = Body()
        world.step = world.grant = None
        root = tmp_path / "self"
        create(root, "慎重。", [])
        stop, worker, session = await started(root, AlwaysDefer(), world)
        try:
            await session.perception.wait_through(world.publish())
            await session.perception.wait_through(world.hit().sequence)
            await until(lambda: len(world.calls) == 1 and session.reflex.running is None)
            for _ in range(12):
                await session.perception.wait_through(world.publish())
                await session.perception.wait_through(world.hit().sequence)
                await asyncio.sleep(0)
            assert len(world.calls) == 1
            world.source = replace(world.source, relative_position=(2.,0.,0.))
            await session.perception.wait_through(world.publish())
            await session.perception.wait_through(world.hit().sequence)
            await until(lambda: len(world.calls) == 2 and session.reflex.running is None)
            assert world.calls[-1] == ("EVADE_INTENT",(-1.,0.))
        finally:
            stop.set()
            await asyncio.wait_for(worker,3)

    asyncio.run(run())


def test_reflex_material_change_and_decay_allow_new_input_without_authority():
    r = Reflex(None,None,None)
    f = frame(1)
    key, evidence = r._evade_premise(f,1,(1.,0.))
    r._evade_denials[key] = (f.observed_at,evidence)
    assert r._evade_redundant(replace(f,sequence=2,observed_at=500),1,(1.,0.))
    changed = replace(f,sequence=2,observed_at=500,
                      observed_objects=ObservedObjects(*f.subject_scope,(ObservedBlock(1,63,0,"dirt"),),()))
    assert not r._evade_redundant(changed,1,(1.,0.))
    assert not r._evade_redundant(replace(f,sequence=2,observed_at=7501),1,(1.,0.))
    assert not r._evade_redundant(f,2,(1.,0.))


def test_unsettled_stop_waits_for_pose_gap_then_independent_current_offer():
    from relay_v02.area_exploration import AreaExploration
    from test_v02_area_move_history import frame as area_frame
    from test_v02_area_move_history import offer

    area = AreaExploration()
    start = offer(area, replace(area_frame(1), observed_at=10_000))
    area.finish_move(start, None, blocked=False, uncertain=True, reason="POSE_UNCONFIRMED")
    assert offer(area, replace(area_frame(2), observed_at=69_999)) is None
    assert offer(area, replace(area_frame(3), observed_at=600_000)) is None
    still_missing = replace(area_frame(4, walk=False), observed_at=600_001)
    assert offer(area, still_missing) is None
    assert offer(area, replace(area_frame(5), observed_at=600_002))
    assert not area._blocked and not area.current_obstructions(area._frame)


@pytest.mark.parametrize("stock,recognized,expected", [
    (1,False,"ACQUIRED"), (3,False,"GOAL_MET"), (0,True,"RESOURCE_RECOGNIZED"), (0,False,None),
])
def test_partial_move_purpose_has_positive_observation_not_absence_or_arrival(stock, recognized, expected):
    from types import SimpleNamespace

    from relay_v02.decision import Capability
    from relay_v02.failure_review import Purpose
    from relay_v02.observations import ObservedDrop
    from relay_v02.perception import State
    from relay_v02.survival import FOOD_RESERVE_GOAL

    p = Purpose(FOOD_RESERVE_GOAL, 1, ("apple",), 2, 0, "observed")
    strategy = Strategy("self","session",1,("world",1),p.goal_id,"MOVE",("frontier","same",20),(p,))
    target = "frontier:2:16"
    candidate = SimpleNamespace(skill=SimpleNamespace(target=target), local_step=None)
    terminal = sample(10, "request:part:0:next", (4.49,0,0), (1,2),
                      stocks=(State("NearbyReady",1), State("Threat",0), State("Inventory",stock,"apple")))
    if recognized:
        terminal = replace(terminal, observed_objects=ObservedObjects("world",1,(),(ObservedDrop(5,1,"apple"),)))
    cap = SimpleNamespace(motive_scope=lambda:strategy.scope,frontier_terminal=lambda _:terminal,
                          perception=SimpleNamespace(body_sequence=12),_frame_scopes=lambda _: {("world",1)},
                          area=SimpleNamespace(coverage_at=lambda _:23),threat_active=lambda:False,
                          witnessed_danger=lambda:False,_move_purposes=lambda _:(p,),
                          classify_entity=lambda _:None)
    result = Result(REF, "FAILED", "DESTINATION_NO_PROGRESS", 1,
                    {"after":10,"native_session":"native","segments":1,"frontier":target,
                     "move_stop_reason":"PLAN_NO_PROGRESS","stopped_route":{"observed_sequence":10}},
                    settled_frame=terminal,terminal_observed=True)
    got = Capability.purpose_assessment(cap,strategy,result,candidate=candidate)
    assert got.coverage_revision_gain == 3
    assert tuple(row["stage"] for row in got.progress) == (() if expected is None else (expected,))
    assert not move_evaluation(result)["arrival"]
