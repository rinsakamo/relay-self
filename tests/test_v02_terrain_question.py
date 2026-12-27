"""The C3 feature ingress and existing SELECT/THINK path, with no live backend or world."""

import asyncio
import json
from dataclasses import asdict, replace

import pytest

from adapters.mineflayer.python_protocol import (
    MineflayerAdapterProtocolError,
    MineflayerObservation,
    parse_mineflayer_line,
)
from relay_v02.decision import CURIOSITY_GOAL
from relay_v02.observations import EnvironmentFeature
from relay_v02.perception import Frame, Perception, State
from test_mineflayer_process_session import observation_line
from test_v02_a2 import until
from test_v02_b1_stop import events, started
from test_v02_c2_question import QuestionBackend
from test_v02_curiosity_question import assert_no_body_operations, option_skills, publish
from test_v02_curiosity_question import native as native


def feature_rows(rows):
    payload = json.loads(observation_line())
    payload["snapshot"]["environment_features"] = rows
    return parse_mineflayer_line(json.dumps(payload)).snapshot.environment_features


def project_features(child):
    receive = child.receive
    child.kind, child.features = None, ()

    async def receive_wire():
        row = await receive()
        if not isinstance(row, MineflayerObservation):
            return row
        return replace(row, snapshot=replace(
            row.snapshot, environment_features=feature_rows(child.features),
        ))

    child.receive = receive_wire


@pytest.mark.parametrize("kind", ["water", "height_change", "chest"])
def test_regular_question_uses_only_the_grounded_direction_and_distance(native, kind):
    root, child, body = native
    project_features(child)
    observed = EnvironmentFeature(kind, "front", 3)

    async def case():
        backend = QuestionBackend(result={"result": {"question": "これは何？", "hypotheses": []}})
        stop, worker, session = await started(root, backend, body)
        try:
            cap = session.execution.capability
            assert session.perception.body_frame.environment_features == ()
            assert cap.goals == {} and not backend.selects
            child.features = [asdict(observed)]
            await publish(session, child)
            await until(lambda: len(events(session, "RUN_ENDED")) == 1)
            assert session.perception.body_frame.environment_features == (observed,)
            (select,) = backend.selects
            assert option_skills(select) == ["QUESTION"]
            assert list(select["options"].values())[-1] == "DEFER"
            (goal,) = select["goals"]
            assert goal["strength"] == 0.1
            assert goal["goal_id"] == CURIOSITY_GOAL
            assert goal["observed_environment"] == asdict(observed)
            (request,) = backend.requests
            think = json.loads(request["messages"][1]["content"])
            assert think["goal"]["observed_environment"] == asdict(observed)
            assert "observed_nearby_kind" not in think
            (run,) = events(session, "RUN_ENDED")
            assert run["reason"] == "QUESTION_REGISTERED"
            record = session.memory.inspect(run["question_id"])["payload"]
            assert record["observation"]["observed_environment"] == asdict(observed)
            assert record["observation"]["opening_sequence"] == goal["sequence"]
            assert record["epistemic_status"] == "HYPOTHETICAL"
            # Position/bearing jitter and a disappearance/reappearance are not new occasions.
            for rows in ([dict(kind=kind, bearing="left", distance=2)], None, [], child.features):
                child.features = rows
                await publish(session, child)
                assert cap.goals[CURIOSITY_GOAL].sequence == goal["sequence"]
            assert len(backend.selects) == len(backend.requests) == 1
            assert_no_body_operations(child, body)
        finally:
            stop.set()
            await asyncio.wait_for(worker, 3)
            assert child.process_returncode == 0

    asyncio.run(case())


def test_no_feature_opening_after_unreadable_view_or_stale_body():
    p = Perception("self", "session")
    feature = EnvironmentFeature("chest", "front", 3)
    frame = Frame("self", "session", 1, 100, (State("BodyHealth", 20),))
    assert p.receive(frame)
    assert p.body_frame.environment_features is None
    assert p.receive(replace(frame, sequence=2, percepts=(State("BodyHealth", 0),), body_change="DIED"))
    assert not p.receive(replace(frame, sequence=3, environment_features=(feature,)))
    assert p.receive(replace(frame, sequence=4, body_change="RESTORED", environment_features=()))
    assert p.body_frame.environment_features == ()
    assert not p.receive(replace(frame, sequence=3, environment_features=(feature,)))
    assert p.body_frame.sequence == 4
    assert feature_rows(None) is None
    assert feature_rows([]) == ()


@pytest.mark.parametrize("bad", [
    [{"kind": "tiles", "bearing": "front", "distance": 3}],
    [{"kind": "chest", "bearing": "behind", "distance": 3}],
    [{"kind": "water", "bearing": "front", "distance": True}],
    [{"kind": "flower", "bearing": "right", "distance": 6}],
    [{"kind": "chest", "bearing": "front", "distance": 3}] * 2,
    [{"kind": "chest", "bearing": "front", "distance": 3}] * 4,
    [{"kind": "chest", "bearing": "front", "distance": 3, "x": 0}],
])
def test_reject_malformed_or_unbounded_wire_evidence(bad):
    with pytest.raises(MineflayerAdapterProtocolError):
        feature_rows(bad)


def test_weak_feature_competes_with_ordinary_eat_and_defer(native):
    root, child, body = native
    project_features(child)

    async def case():
        backend = QuestionBackend(mode="defer-first")
        stop, worker, session = await started(root, backend, body)
        try:
            child.food, child.features = 12, [dict(kind="water", bearing="front", distance=4)]
            await publish(session, child)
            await until(lambda: backend.selects and not session.execution.recognition.locked())
            (select,) = backend.selects
            assert option_skills(select) == ["EAT", "QUESTION"]
            assert list(select["options"].values())[-1] == "DEFER"
            child.features = [dict(kind="water", bearing="left", distance=3)]
            await publish(session, child)
            await until(lambda: not session.execution.pending.is_set())
            assert len(backend.selects) == 1 and not backend.requests
            assert_no_body_operations(child, body)
        finally:
            stop.set()
            await asyncio.wait_for(worker, 3)

    asyncio.run(case())


def test_unreadable_source_invalidates_pending_think_without_recording_absence(native):
    root, child, body = native
    project_features(child)

    async def case():
        backend = QuestionBackend(mode="hold")
        stop, worker, session = await started(root, backend, body)
        try:
            child.features = [dict(kind="height_change", bearing="front", distance=2)]
            await publish(session, child)
            await until(backend.dispatched.is_set)
            goal = session.execution.capability.goals[CURIOSITY_GOAL]
            child.features = None
            await publish(session, child)
            assert session.perception.body_frame.environment_features is None
            assert session.execution.capability.goals[CURIOSITY_GOAL] is goal
            assert session.execution.capability.curiosity_question() is None
            backend.release.set()
            await until(lambda: events(session, "RUN_ENDED"))
            (run,) = events(session, "RUN_ENDED")
            assert run["reason"] == "QUESTION_HISTORICAL" and len(backend.requests) == 1
            record = session.memory.inspect(run["question_id"])["payload"]
            assert record["observation"]["historical_context"] == "OBSERVATION_UNSAMPLED"
            assert record["epistemic_status"] == "HYPOTHETICAL"
            assert not run.get("inspection_offered")
            assert_no_body_operations(child, body)
        finally:
            backend.release.set()
            stop.set()
            await asyncio.wait_for(worker, 3)

    asyncio.run(case())


@pytest.mark.parametrize("near_entity", [True, False])
def test_unoffered_feature_uses_current_observation_after_the_first_question(native, near_entity):
    root, child, body = native
    project_features(child)
    first = "pig" if near_entity else "water"
    chest = dict(kind="chest", bearing="left", distance=3)

    async def case():
        backend = QuestionBackend(mode="hold", result={"result": {"question": "何がある？", "hypotheses": []}})
        stop, worker, session = await started(root, backend, body)
        try:
            child.kind = "pig" if near_entity else None
            other = [] if near_entity else [dict(kind="water", bearing="front", distance=2)]
            child.features = [*other, chest]
            await publish(session, child)
            await until(backend.dispatched.is_set)
            cap = session.execution.capability
            offered = cap.goals[CURIOSITY_GOAL]
            assert (offered.observed_kind or offered.observed_feature.kind) == first
            moved_chest = dict(chest, bearing="front", distance=4)
            child.features = [*other, moved_chest]
            await publish(session, child)
            assert cap.goals[CURIOSITY_GOAL] is offered and len(backend.selects) == 1
            # A hint's jitter didn't interrupt the running question. Its actual
            # completion creates room for a still-observed, unfeatured type.
            backend.release.set()
            await until(lambda: len(events(session, "RUN_ENDED")) == 1)
            await publish(session, child)
            await until(lambda: len(events(session, "RUN_ENDED")) == 2)
            assert len(backend.selects) == 2
            assert cap.goals[CURIOSITY_GOAL].observed_feature == EnvironmentFeature(**moved_chest)
            await publish(session, child)
            assert len(backend.selects) == 2
            assert_no_body_operations(child, body)
        finally:
            backend.release.set()
            stop.set()
            await asyncio.wait_for(worker, 3)

    asyncio.run(case())
