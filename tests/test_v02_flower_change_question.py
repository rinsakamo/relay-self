"""One seen flower to seen air; the regular Runtime decides whether to think."""

import asyncio
import json
from dataclasses import replace

import pytest

from adapters.mineflayer.python_protocol import (
    MineflayerAdapterProtocolError,
    MineflayerObservation,
    parse_mineflayer_line,
)
from relay_v02.decision import CHANGE_GOAL, Schema
from relay_v02.perception import Frame, Perception, State
from test_mineflayer_process_session import observation_line
from test_v02_a2 import until
from test_v02_b1_stop import events, started
from test_v02_c2_question import QuestionBackend
from test_v02_curiosity_question import assert_no_body_operations, option_skills, publish
from test_v02_curiosity_question import native as native

FLOWER = dict(level="minecraft:overworld", epoch=1, x=0, y=64, z=-1, kind="flower")
AIR = dict(FLOWER, kind="air")


def snapshot_cells(*cells, bound=True):
    payload = json.loads(observation_line())
    if bound:
        payload["snapshot"]["actor"] = dict(entity_id=10, spawn_seq=1)
    payload["snapshot"]["environment_cells"] = list(cells)
    return parse_mineflayer_line(json.dumps(payload)).snapshot.environment_cells


def attach_cell_fixture(child):
    receive = child.receive
    child.kind, child.cells = None, ()

    async def receive_wire():
        row = await receive()
        if not isinstance(row, MineflayerObservation):
            return row
        return replace(row, snapshot=replace(
            row.snapshot, environment_cells=snapshot_cells(*child.cells),
        ))

    child.receive = receive_wire


def test_livebody_can_project_seen_loss_through_normal_select_and_think(native):
    root, child, body = native
    attach_cell_fixture(child)

    async def case():
        backend = QuestionBackend(result={"result": {"question": "花はどうなった？", "hypotheses": []}})
        stop, worker, session = await started(root, backend, body)
        try:
            cap = session.execution.capability
            child.cells = (FLOWER,)
            await publish(session, child)
            flower_sequence = session.perception.body_sequence
            assert CHANGE_GOAL not in cap.goals and not backend.selects
            child.cells = ()  # An intervening absent sample is not a change.
            await publish(session, child)
            assert CHANGE_GOAL not in cap.goals and not backend.selects

            child.cells = (AIR,)
            await publish(session, child)
            await until(lambda: len(events(session, "RUN_ENDED")) == 1)
            goal = cap.goals[CHANGE_GOAL]
            assert goal.sequence == session.perception.body_sequence
            assert goal.observed_change.before_sequence == flower_sequence
            (select,) = backend.selects
            assert option_skills(select) == ["QUESTION"]
            assert list(select["options"].values())[-1] == "DEFER"
            assert select["goals"][0]["strength"] == 0.1
            assert "花" in select["goals"][0]["description"]
            (request,) = backend.requests
            think = json.loads(request["messages"][1]["content"])
            assert think["goal"]["observed_change"] == {
                "before_sequence": flower_sequence, "before": "flower", "after": AIR,
            }
            (run,) = events(session, "RUN_ENDED")
            assert run["reason"] == "QUESTION_REGISTERED"
            record = session.memory.inspect(run["question_id"])["payload"]
            assert record["observation"]["observed_change"] == think["goal"]["observed_change"]
            assert record["epistemic_status"] == "HYPOTHETICAL"
            for _ in range(3):
                await publish(session, child)
            assert cap.goals[CHANGE_GOAL] is goal and len(backend.selects) == 1
            assert_no_body_operations(child, body)
        finally:
            stop.set()
            await asyncio.wait_for(worker, 3)

    asyncio.run(case())


@pytest.mark.parametrize("mismatch", [
    {"x": 1}, {"level": "minecraft:the_nether"}, {"epoch": 2},
])
def test_mismatched_cell_or_world_does_not_turn_air_into_loss(mismatch):
    saves = []
    schema = Schema(saves.append)
    p = Perception("self", "session")
    p.subscribe_frames(schema.observe_surroundings)
    before = Frame("self", "session", 1, 100, (State("BodyHealth", 20),),
                   environment_cells=snapshot_cells(FLOWER))
    assert p.receive(before)
    assert p.receive(replace(before, sequence=2,
                             environment_cells=snapshot_cells(dict(AIR, **mismatch))))
    assert not saves


def test_body_reset_and_rejected_observation_are_not_comparison_bases():
    changes = []
    schema = Schema(changes.append)
    p = Perception("self", "session")
    p.subscribe_frames(schema.observe_surroundings)
    sight = snapshot_cells(FLOWER)
    first = Frame("self", "session", 1, 100, (State("BodyHealth", 20),))
    assert p.receive(first)
    assert not p.receive(replace(first, session_id="previous", sequence=8, environment_cells=sight))
    assert p.receive(replace(first, sequence=2, environment_cells=snapshot_cells(AIR)))
    assert not changes
    assert p.receive(replace(first, sequence=3, environment_cells=sight))
    assert p.receive(replace(first, sequence=4, percepts=(State("BodyHealth", 0),),
                             body_change="DIED"))
    assert not p.receive(replace(first, sequence=5, environment_cells=sight))
    assert p.receive(replace(first, sequence=6, body_change="RESTORED",
                             environment_cells=snapshot_cells(AIR)))
    assert not changes


@pytest.mark.parametrize("cell", [
    {**AIR, "epoch": True}, {**AIR, "epoch": 0}, {**AIR, "x": 30_000_001},
    {**AIR, "y": 64.1}, {**AIR, "kind": "unknown"}, {**AIR, "level": ""},
    {**AIR, "direction": "ahead"}, [AIR], "air",
])
def test_invalid_or_foreign_native_cell_is_not_evidence(cell):
    with pytest.raises(MineflayerAdapterProtocolError):
        snapshot_cells(cell)


def test_native_cell_requires_an_attached_body():
    with pytest.raises(MineflayerAdapterProtocolError):
        snapshot_cells(FLOWER, bound=False)


def test_seen_loss_competes_with_eat_and_defer_does_not_retrigger(native):
    root, child, body = native
    attach_cell_fixture(child)

    async def case():
        backend = QuestionBackend(mode="defer-first")
        stop, worker, session = await started(root, backend, body)
        try:
            child.cells = (FLOWER,)
            await publish(session, child)
            child.food, child.cells = 12, (AIR,)
            await publish(session, child)
            await until(lambda: session.execution.defers == 1)
            (select,) = backend.selects
            assert option_skills(select) == ["EAT", "QUESTION"]
            assert list(select["options"].values())[-1] == "DEFER"
            await publish(session, child)
            assert len(backend.selects) == 1 and not backend.requests
            assert_no_body_operations(child, body)
        finally:
            stop.set()
            await asyncio.wait_for(worker, 3)

    asyncio.run(case())


def test_loss_of_sight_revokes_think_and_does_not_resubmit_same_change(native):
    root, child, body = native
    attach_cell_fixture(child)

    async def case():
        backend = QuestionBackend(mode="hold")
        stop, worker, session = await started(root, backend, body)
        try:
            child.cells = (FLOWER,)
            await publish(session, child)
            child.cells = (AIR,)
            await publish(session, child)
            await until(backend.dispatched.is_set)
            child.cells = ()
            await publish(session, child)
            assert session.execution.capability.curiosity_question(CHANGE_GOAL) is None
            backend.release.set()
            await until(lambda: len(events(session, "RUN_ENDED")) == 1)
            (run,) = events(session, "RUN_ENDED")
            assert run["reason"] == "QUESTION_HISTORICAL"
            record = session.memory.inspect(run["question_id"])["payload"]
            assert record["observation"]["historical_context"] == "OBSERVATION_UNSAMPLED"
            assert not run.get("inspection_offered")
            child.cells = (AIR,)
            await publish(session, child)
            assert len(backend.selects) == len(backend.requests) == 1
            assert_no_body_operations(child, body)
        finally:
            backend.release.set()
            stop.set()
            await asyncio.wait_for(worker, 3)

    asyncio.run(case())



@pytest.mark.parametrize("cells", [
    (FLOWER, dict(FLOWER, x=1)), (FLOWER, AIR), (FLOWER, dict(AIR, x=1, epoch=2)),
    (FLOWER, dict(AIR, x=1), dict(AIR, x=2)),
])
def test_wire_limits_two_distinct_kinds_in_the_same_world_lifetime(cells):
    with pytest.raises(MineflayerAdapterProtocolError):
        snapshot_cells(*cells)


def test_next_flower_does_not_starve_or_revoke_a_still_visible_change(native):
    root, child, body = native
    attach_cell_fixture(child)

    async def case():
        backend = QuestionBackend(mode="hold")
        stop, worker, session = await started(root, backend, body)
        try:
            child.cells = (FLOWER,)
            await publish(session, child)
            next_flower = dict(FLOWER, z=-2)
            child.cells = (next_flower, AIR)
            await publish(session, child)
            await until(backend.dispatched.is_set)
            cap = session.execution.capability
            first = cap.goals[CHANGE_GOAL].observed_change
            assert first.after.z == -1
            await publish(session, child)
            second_baseline = session.perception.body_sequence
            assert cap.curiosity_question(CHANGE_GOAL) is not None
            backend.release.set()
            await until(lambda: len(events(session, "RUN_ENDED")) == 1)
            child.cells = (dict(next_flower, kind="air"),)
            await publish(session, child)
            await until(lambda: len(events(session, "RUN_ENDED")) == 2)
            second = cap.goals[CHANGE_GOAL].observed_change
            assert second.after.z == -2 and second.before_sequence == second_baseline
            assert all(run["reason"] == "QUESTION_REGISTERED"
                       for run in events(session, "RUN_ENDED"))
            assert_no_body_operations(child, body)
        finally:
            backend.release.set()
            stop.set()
            await asyncio.wait_for(worker, 3)

    asyncio.run(case())
