"""Weak exploration motive; one actual observed entity/place, no following."""

import asyncio
import json
from dataclasses import replace
from types import SimpleNamespace

import pytest

from adapters.mineflayer.python_protocol import MineflayerAdapterProtocolError
from relay_v02.decision import APPROACH_GOAL, STEP_GOAL, THREAT_GOAL, Capability, Goal, Schema
from relay_v02.perception import Frame, Perception, State
from relay_v02.storage import restore
from relay_v02.think import NeedTargetType
from relay_v02.walk import WALK_STRENGTH, ApproachSubject, WalkDestination, WalkView
from test_v02_a2 import until
from test_v02_b1_stop import ControlledBackend, events, started
from test_v02_b2_move import rows
from test_v02_b2_self_damage import enqueue
from test_v02_c_move_destination_runtime import configured, journal_runs
from test_v02_c_walk_native import WalkOnce
from test_v02_destination_move_wire import ANCHOR, add_step, parse, wire


def publish(cap, seq, place, *, threat=0, hunger=20, health=20, position=(0, 64, 0), route_only=False):
    p = cap.perception
    view = WalkView("forward", place.source, place.kind, (0., 0.), (0., 1.), place, route_only=route_only)
    cells = tuple(State("Position" + k, v) for k, v in zip("XYZ", position, strict=True))
    assert p.receive(Frame(
        p.self_id, p.session_id, seq, seq, (
            State("BodyHealth", health), State("BodyHunger", hunger), State("Inventory", 1, "bread"),
            State("Stationary", 1), State("NearbyReady", 1), State("HandReady", 1),
            State("StepOpen", 1), State("AtStep", 0), State("StepTarget", seq),
            State("Threat", threat), *cells,
        ), walk=view,
    ))
    cap.exploration.observe_walk(p, cap.operations)
    cap.exploration.observe_approach(p, cap.operations)


def capability(*operations):
    memory = SimpleNamespace(classify=lambda target: NeedTargetType.FOOD if target == "bread" else None,
                             classified=lambda category: ("bread",) if category == "Food" else ())
    cap = Capability(Perception("self", "session"), memory)
    cap.operations = frozenset(operations)
    cap.exploration = Schema(cap.replace)
    cap.perception.subscribe(Schema.rules, cap.exploration.observe)
    return cap


SHEEP = WalkDestination(2, 0, 64, 6, "nearby", "sheep", ApproachSubject(37, 1))


@pytest.mark.parametrize("source", ["nearby", "look"])
def test_novel_subject_reuses_move_without_hunger_or_duplicate_step(source):
    cap = capability("MOVE", "LOOK")
    place = replace(SHEEP, source=source)
    publish(cap, 2, place)
    option, = cap.candidates()
    assert option.skill.skill_id == "MOVE" and option.goal_id == APPROACH_GOAL
    assert option.score == WALK_STRENGTH and option.skill.target == place.target
    assert option.approach.place.subject == place.subject and "approach" not in option.view()
    assert "sheep" in cap.goals[APPROACH_GOAL].description


@pytest.mark.parametrize(("condition", "field", "value"), [
    ("near", "position", (0, 64, 4)),
    ("unknown-threat", "threat", None), ("danger", "threat", 1),
])
def test_unready_or_already_near_subject_never_competes(condition, field, value):
    cap = capability("MOVE")
    publish(cap, 2, SHEEP, **{field: value})
    assert APPROACH_GOAL not in cap.goals, condition
    assert all(c.skill.target != SHEEP.target for c in cap.candidates())


@pytest.mark.parametrize("dy", [-3, -1, 1])
@pytest.mark.parametrize("route_only", [False, True])
def test_subject_on_neighboring_height_can_be_offered_from_fresh_body_route(dy, route_only):
    cap = capability("MOVE")
    place = replace(SHEEP, y=64 + dy)
    publish(cap, 2, place, route_only=route_only)
    option, = cap.candidates()
    assert option.goal_id == APPROACH_GOAL and option.skill.target == place.target
    assert option.approach.place == place
    # A same-height arrival is still required: horizontal proximity alone
    # neither proves the goal completed nor consumes the tracked subject.
    assert not place.reached((0, 64, 6))


def test_current_qualified_subject_persists_but_missing_or_unavailable_cannot_take_a_slot():
    cap = capability("MOVE")
    publish(cap, 2, SHEEP)
    assert cap.approach_candidate()
    publish(cap, 67, SHEEP)
    assert APPROACH_GOAL in cap.goals and cap.approach_candidate()
    publish(cap, 68, replace(SHEEP, seq=68, subject=None))
    assert APPROACH_GOAL not in cap.goals  # Old unbranded place still works.
    assert next(cap.candidates()).skill.target == "place:68:0:64:6"
    cap.operations = frozenset()
    publish(cap, 69, replace(SHEEP, seq=69))
    assert not tuple(cap.candidates())


def test_unrelated_sequences_preserve_latest_body_grant_actual_withdrawal_removes_candidate():
    cap = capability("MOVE")
    publish(cap, 2, SHEEP)
    assert cap.approach_candidate()
    p = cap.perception
    assert p.receive(Frame(p.self_id, p.session_id, 67, 67, ()))
    assert p.body_sequence == 2
    assert APPROACH_GOAL in cap.goals and cap.approach_candidate()
    assert APPROACH_GOAL in {g.goal_id for g in cap.selection_goals()}
    # A later Body observation actually withdraws the grant.
    assert p.receive(Frame(p.self_id, p.session_id, 68, 68, (
        State("BodyHealth", 20), State("StepOpen", 0), State("AtStep", 0),
        State("StepTarget", None), State("NearbyReady", 1),
    )))
    assert not cap.approach_candidate()
    assert APPROACH_GOAL not in {g.goal_id for g in cap.selection_goals()}


def test_stronger_eat_and_rest_keep_their_places():
    cap = capability("MOVE", "REST", "EAT")
    publish(cap, 2, SHEEP, hunger=8, health=12)
    assert APPROACH_GOAL in cap.goals
    assert {c.skill.skill_id for c in cap.candidates()} == {"EAT", "REST"}


def test_damage_without_known_attacker_withdraws_candidate_before_it_is_ranked():
    cap = capability("MOVE")
    publish(cap, 2, SHEEP)
    assert cap.approach_candidate()
    cap.replace(Goal(THREAT_GOAL, 0.95, "damage without hostile target", 3))
    assert APPROACH_GOAL in cap.goals and not cap.approach_candidate()
    assert APPROACH_GOAL not in {g.goal_id for g in cap.selection_goals()}


def test_one_witnessed_arrival_per_incarnation_not_per_kind_or_position():
    cap = capability("MOVE")
    publish(cap, 2, SHEEP)
    option, = cap.candidates()
    cap.completed_approach(option, SimpleNamespace(
        outcome="SUCCESS", reason="DESTINATION_ARRIVED", evidence={"destination": SHEEP.cell},
    ))
    same_elsewhere = replace(SHEEP, seq=3, z=8)
    publish(cap, 3, same_elsewhere)
    step, = cap.candidates()
    assert step.goal_id == STEP_GOAL and step.skill.target == "step:3"
    assert "sheep" not in cap.goals[STEP_GOAL].description
    assert APPROACH_GOAL not in cap.goals
    distinct = replace(SHEEP, seq=4, subject=ApproachSubject(37, 4))
    publish(cap, 4, distinct)
    assert next(cap.candidates()).approach.place == distinct


@pytest.mark.parametrize("subject", [
    None, {"entity_id": True, "born_seq": 2}, {"entity_id": 10, "born_seq": 2},
    {"entity_id": 37, "born_seq": 0}, {"entity_id": 37, "born_seq": 6},
    {"entity_id": 37, "born_seq": 2, "extra": 1}, {"entity_id": 37},
])
def test_wire_subject_is_optional_typed_and_not_self_or_future(subject):
    row = wire()
    add_step(row, ANCHOR | {"subject": subject})
    with pytest.raises(MineflayerAdapterProtocolError):
        parse(row)
    add_step(row, ANCHOR | {"subject": {"entity_id": 37, "born_seq": 2}})
    decoded = parse(row).snapshot.footing.walk.destination
    assert decoded.subject == ApproachSubject(37, 2) and decoded.target.startswith("place:5:")


@pytest.mark.parametrize("regional", [False, True])
def test_actual_runtime_native_channel_and_wal_use_one_ordinary_approach(
    tmp_path, monkeypatch, regional,
):
    root, journal, child, body = configured(tmp_path, monkeypatch, "arrival", approach=True)

    async def scenario():
        backend = WalkOnce()
        stop, worker, session = await started(root, backend, body, explore_regions=regional)
        try:
            await until(lambda: bool(events(session, "RUN_ENDED")))
            selected, = events(session, "SELECTED")
            ended, = events(session, "RUN_ENDED")
            assert selected["goal_id"] == APPROACH_GOAL and selected["target"] == child.target
            assert (ended["outcome"], ended["reason"]) == ("SUCCESS", "DESTINATION_ARRIVED")
            assert set(session.execution.capability.exploration._approached) == {ApproachSubject(37, 2)}
            assert journal_runs(journal.path, child) == {selected["run_id"]}
            assert child.sent == ["start", "stop"]
            assert len(backend.decisions) == 1
            options = backend.decisions[0]["options"]
            assert len(options) == (3 if regional else 2)
            assert options["A"]["goal_id"] == APPROACH_GOAL
            if regional:
                assert options["B"]["skill"]["target"] == "frontier:2:16"
            assert "entity_id" not in json.dumps(backend.decisions[0])
            assert "born_seq" not in json.dumps(backend.decisions[0])
        finally:
            stop.set()
            await asyncio.wait_for(worker, 3)
        assert restore(root).generation >= 1

    asyncio.run(scenario())


@pytest.mark.parametrize("dy,case,outcome,reason", [
    (1, "arrival", "SUCCESS", "DESTINATION_ARRIVED"),
    (-3, "arrival", "SUCCESS", "DESTINATION_ARRIVED"),
    (-1, "blocked", "FAILED", "DESTINATION_BLOCKED"),
])
def test_vertical_subject_route_through_normal_runtime_and_linked_stop(
    tmp_path, monkeypatch, dy, case, outcome, reason,
):
    root, journal, child, body = configured(
        tmp_path, monkeypatch, case, approach=True, height_delta=dy, route_only=True,
    )

    async def scenario():
        backend = WalkOnce()
        stop, worker, session = await started(root, backend, body, explore_regions=True)
        try:
            await until(lambda: bool(events(session, "RUN_ENDED")))
            selected, = events(session, "SELECTED")
            ended, = events(session, "RUN_ENDED")
            assert selected["goal_id"] == APPROACH_GOAL and selected["target"] == child.target
            assert (ended["outcome"], ended["reason"]) == (outcome, reason)
            assert set(session.execution.capability.exploration._approached) == (
                {ApproachSubject(37, 2)} if outcome == "SUCCESS" else set()
            )
            assert journal_runs(journal.path, child) == {selected["run_id"]}
            assert child.sent == ["start", "stop"] and journal.ready()
            assert len(backend.decisions) == 1
            options = backend.decisions[0]["options"]
            assert len(options) == 2 and options["A"]["goal_id"] == APPROACH_GOAL
            assert options["B"] == "DEFER"  # Never borrow a subject-specific route as frontier.
        finally:
            stop.set()
            await asyncio.wait_for(worker, 3)

    asyncio.run(scenario())


@pytest.mark.parametrize("what", ["defer", "lost", "damage"])
def test_defer_and_lost_or_danger_during_select_have_no_start_or_retry(tmp_path, monkeypatch, what):
    root, journal, child, body = configured(tmp_path, monkeypatch, "arrival", approach=True)

    async def scenario():
        backend = ControlledBackend()
        stop, worker, session = await started(root, backend, body, explore_regions=True)
        try:
            await until(lambda: bool(backend.requests))
            options = backend.prompts[0]["options"]
            assert len(options) == 3
            assert options["A"]["goal_id"] == APPROACH_GOAL
            assert options["B"]["skill"]["target"] == "frontier:2:16"
            if what == "lost":
                child.site = None
                child.emit("move")
                await session.perception.wait_through(child.seq)
            if what == "damage":
                p = session.perception
                seq = p.body_sequence
                enqueue(child, source=7)
                await p.wait_through(child.seq)
                assert seq == p.body_sequence and p.get("Threat").state.value == 0
                assert THREAT_GOAL in session.execution.capability.goals
            backend.requests[0].reply.set_result("C" if what == "defer" else "A")
            if what == "damage":
                # Another ordinary, positively granted frontier may now be
                # considered after the selected approach was canceled. Keep
                # the proxy explicitly at DEFER, never authorize that MOVE.
                await until(lambda: len(backend.requests) == 2)
                new_options = backend.prompts[1]["options"]
                assert not any(row != "DEFER" and row["goal_id"] == APPROACH_GOAL
                               for row in new_options.values())
                assert any(row != "DEFER" and row["skill"]["target"].startswith("frontier:")
                           for row in new_options.values())
                backend.requests[1].reply.set_result(next(k for k, v in new_options.items() if v == "DEFER"))
            await until(lambda: session.execution.cognition.phase == "IDLE")
            if what == "damage":
                # Ordinary fresh frames clear this fixture's transient damage.
                # This is a new decision, not a replay of the canceled choice.
                child.emit("move")
                await session.perception.wait_through(child.seq)
                await until(lambda: len(backend.requests) == 3)
                after_clear = backend.prompts[2]["options"]
                assert any(row != "DEFER" and row["goal_id"] == APPROACH_GOAL
                           for row in after_clear.values())
                assert not events(session, "SELECTED") and not child.sent
                backend.requests[2].reply.set_result(next(k for k, v in after_clear.items() if v == "DEFER"))
                await until(lambda: session.execution.cognition.phase == "IDLE")
            # Repeated accepted samples do not cause retries.
            for _ in range(16):
                child.emit("move")
            await session.perception.wait_through(child.seq)
            assert len(backend.requests) == (3 if what == "damage" else 1) and not events(session, "SELECTED")
            assert not session.execution.capability.exploration._approached
            assert not child.sent and not rows(journal.path) and journal.ready()
        finally:
            stop.set()
            await asyncio.wait_for(worker, 3)

    asyncio.run(scenario())


def test_native_before_probe_can_still_withdraw_without_wal_or_start(tmp_path, monkeypatch):
    root, journal, child, body = configured(tmp_path, monkeypatch, "arrival", approach=True)
    child.revoke_before = True

    async def scenario():
        backend = WalkOnce()
        stop, worker, session = await started(root, backend, body)
        try:
            await until(lambda: bool(events(session, "RUN_ENDED")))
            ended, = events(session, "RUN_ENDED")
            assert ended["goal_id"] == APPROACH_GOAL and ended["reason"] == "STALE_TARGET"
            assert not child.sent and not rows(journal.path) and journal.ready()
            assert len(backend.decisions) == 1
        finally:
            stop.set()
            await asyncio.wait_for(worker, 3)

    asyncio.run(scenario())

def test_approach_capacity_keeps_distinct_incarnations_and_same_recent_suppression():
    cap = capability("MOVE")
    for seq in range(2, 260):
        place = replace(SHEEP, seq=seq, subject=ApproachSubject(37, seq))
        publish(cap, seq, place)
        option = cap.approach_candidate()
        assert option is not None
        cap.completed_approach(option, SimpleNamespace(
            outcome="SUCCESS", reason="DESTINATION_ARRIVED", evidence={"destination": place.cell},
        ))
    assert len(cap.exploration._approached) == 256
    for seq in range(260, 270):
        publish(cap, seq, replace(place, seq=seq))
        assert cap.approach_candidate() is None
