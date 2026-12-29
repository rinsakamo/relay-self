"""Purpose-linked QUESTION: real Context, typed Memory and current Body offers."""
import json
from dataclasses import replace
from pathlib import Path

import pytest

from relay_v02.action_learning import (
    ActionExperiment,
    ActionPrediction,
    OutcomeWitness,
)
from relay_v02.area_exploration import AREA_GOAL, AreaExploration
from relay_v02.decision import ROUTE_REVIEW_GOAL, Goal
from relay_v02.llama_think import question_payload
from relay_v02.memory import memory
from relay_v02.perception import State
from relay_v02.plugins import Ref
from relay_v02.think import Hypothesis, QuestionInput, QuestionResult, parse_question
from relay_v02.walk import FrontierDirection, WalkDestination, WalkView
from test_v02_question_projection import route_fixture


def measured(mem, probe, label, sequence=4):
    ref = Ref(*probe.scope[:2], "think:" + label, "question:" + label)
    source = QuestionInput(ref, "goal", 1, sequence, "{}", action_refs=(("act:1", probe),))
    prediction = ActionPrediction(0, probe, 1)
    record = mem.register_question(QuestionResult(source, "過去の測定", (Hypothesis("除去", "独立観測"),),
                                                  action_prediction=prediction))
    result = mem.verify_action_experiment(ActionExperiment(record, sequence, prediction),
        Ref(*probe.scope[:2], "run:" + label, "request:" + label),
        OutcomeWitness(probe.scope, sequence+1, sequence+2, 1), reason="OBSERVED_BLOCK_REMOVAL")
    assert result["status"] == "SUPPORTED"
    return result["knowledge_id"]


def scene(tmp_path, *, continuation=True, learned=True, limit=4096, export=None, local_step=False):
    """A blocked direction, an observed alternative route (or none), and actual typed Memory."""
    cap, ctx, _, _ = route_fixture(tmp_path, crowded=False)
    p = cap.perception
    cap.area = AreaExploration()
    cap.frontier = True
    cap.replace(Goal(AREA_GOAL, .07, "まだ調べていない範囲を確かめたい", p.sequence))
    known_cell = p.body_frame.terrain_choices[0].cell
    remembered_id = None
    with memory(tmp_path / "self", p.self_id) as db:
        cap.memory = db
        original, *_ = cap.action_probes()
        if learned:
            # Distinct older cells are separate measurements, not proof of a
            # current route. One exact same-condition measurement is relevant.
            for i in range(9):
                measured(db, replace(original, cell=(20+i,64,0)), str(i))
            remembered_id = measured(db, original, "exact")
        frame = p.body_frame
        fresh = frame.sequence + 20
        facts = tuple(row for row in frame.percepts if row.type not in {"StepOpen", "StepTarget", "AtStep"})
        facts += (State("StepOpen", 1 if continuation else None),
                  State("StepTarget", fresh if continuation else None), State("AtStep", 0))
        walk = WalkView("forward", origin_xz=(0.,0.), direction_xz=(0.,1.), route_only=True,
                        frontiers=(FrontierDirection("forward", (0.,1.)),), frontiers_checked=True) if continuation else None
        if local_step:
            place = WalkDestination(fresh, 0, 64, -1, "nearby", "step")
            walk = WalkView("back", origin_xz=(0.,0.), direction_xz=(0.,-1.), route_only=True,
                            destination=place, frontiers_checked=True, fixed_destinations=(place,))
        assert p.receive(replace(frame, sequence=fresh, observed_at=fresh, percepts=facts, walk=walk))
        cap.area.observe(p.body_frame, p.body_epoch, track_location=True)
        route = p.body_frame.route_obstruction
        cap.replace(Goal(ROUTE_REVIEW_GOAL, .15, "通路の条件を確認したい", fresh, review=route))
        selected = cap.curiosity_question(ROUTE_REVIEW_GOAL)
        assert selected is not None
        ref = Ref(p.self_id, p.session_id, "route-review", "route-compile")
        source = ctx.compile_question(selected, ref, limit)
        assert source is not None
        data = json.loads(source.prompt)
        packet = question_payload(source, model="fixture", max_tokens=256)
        if export is not None:
            # Exact prompt / response schema plus true eligible and fitted
            # aliases; metadata never enables a physical action.
            Path(export).write_text(json.dumps({"prompt": data, "wire": packet,
                "candidate_labels": {k: v.view() for k,v in source.action_refs},
                "next_goal_labels": {k:v.view() for k,v in source.next_goal_refs},
                "long_goal_labels": {k:v.view() for k,v in source.long_goal_options},
                "eligible": [v.view() for v in cap.action_probes()]}, ensure_ascii=False, indent=2))
        return data, source, tuple(cap.action_probes()), remembered_id, known_cell


@pytest.mark.parametrize("continuation", [True, False])
def test_progress_separates_historical_removal_and_current_travel(tmp_path, monkeypatch, continuation):
    monkeypatch.setattr("relay_v02.memory.now", lambda: "2000-01-01T00:00:00+00:00")
    data, source, eligible, prior, known_cell = scene(tmp_path, continuation=continuation)
    progress = data["purpose_progress"]
    assert progress["remaining"] == "ROUTE_OUTCOME" and progress["state"] == "UNVERIFIED"
    assert data["retrieved_verification"]["record_id"] == prior
    assert data["retrieved_verification"]["operation"] == "DIG"
    assert data["retrieved_verification"]["observed_outcome"] == "SUCCESS"
    assert tuple(data["retrieved_verification"]["action_cell"]) == known_cell
    assert set(dict(source.action_refs).values()) <= set(eligible)
    if continuation:
        assert set(progress["direct_tests"]) == {alias for alias,probe in source.action_refs if probe.operation == "MOVE"}
        assert source.action_refs[0][1].operation == "MOVE"
    else:
        assert not progress["direct_tests"] and not any(probe.operation == "MOVE" for _,probe in source.action_refs)
    # Typed parser still permits REFLECT; no action or inference is forced.
    reply = parse_question(source, '{"result":{"question":"まだ分からない","hypotheses":[],"intent":{"kind":"REFLECT"}}}')
    assert reply is not None and reply.action_prediction is None and reply.long_goal is None
    assert len(source.prompt) <= 4096


def test_progress_remeasurement_is_eligible_but_not_first(tmp_path, monkeypatch):
    monkeypatch.setattr("relay_v02.memory.now", lambda: "2000-01-01T00:00:00+00:00")
    data, source, eligible, _, known_cell = scene(tmp_path, continuation=False)
    assert data["purpose_progress"]["direct_tests"] == []
    assert source.action_refs[0][1].cell != known_cell
    # Full candidate set retains the previously measured cell; a tight
    # bounded alias list can prioritize different current tests instead.
    assert any(p.cell == known_cell for p in eligible)
    assert source.next_goal_refs[0][1].cell != known_cell
    assert next(v for _,v in source.long_goal_options if v.kind == "terrain").cell != known_cell


def test_prior_measurement_does_not_change_live_capabilities_or_require_knowledge(tmp_path, monkeypatch):
    monkeypatch.setattr("relay_v02.memory.now", lambda: "2000-01-01T00:00:00+00:00")
    a, b = tmp_path/"a", tmp_path/"b"
    a.mkdir()
    b.mkdir()
    learned, source, eligible, _, _ = scene(a, continuation=False)
    unlearned, before, plain_eligible, _, _ = scene(b, continuation=False, learned=False)
    assert "retrieved_verification" not in unlearned
    assert learned["purpose_progress"]["state"] == unlearned["purpose_progress"]["state"] == "UNVERIFIED"
    assert [p.view() for p in eligible] == [p.view() for p in plain_eligible]
    assert set(p.view()["operation"] for _,p in source.action_refs) == set(p.view()["operation"] for _,p in before.action_refs)


@pytest.mark.parametrize("continuation", [True, False])
def test_progress_fits_tight_budget_with_current_alternatives(tmp_path, monkeypatch, continuation):
    monkeypatch.setattr("relay_v02.memory.now", lambda: "2000-01-01T00:00:00+00:00")
    data, source, eligible, _, _ = scene(tmp_path, continuation=continuation, limit=2048)
    assert len(source.prompt) <= 2048
    assert source.action_refs and source.next_goal_refs and source.long_goal_options
    assert set(dict(source.action_refs).values()) <= set(eligible)
    assert bool(data["purpose_progress"]["direct_tests"]) is continuation
    assert all(alias in dict(source.action_refs) for alias in data["purpose_progress"]["direct_tests"])


def test_local_move_is_an_intermediate_outcome_not_a_full_route(tmp_path, monkeypatch):
    monkeypatch.setattr("relay_v02.memory.now", lambda: "2000-01-01T00:00:00+00:00")
    data, source, eligible, _, _ = scene(tmp_path, local_step=True)
    first, local = source.action_refs[0]
    assert (local.operation, local.subject, local.cell) == ("MOVE", "route_step", (0, 64, -1))
    assert local in eligible and data["action_options"][first]["subject"] == "route_step"
    assert data["purpose_progress"]["remaining"] == "ROUTE_OUTCOME"
    assert data["purpose_progress"]["state"] == "UNVERIFIED"
    assert not data["purpose_progress"]["direct_tests"]
    assert data["retrieved_verification"]["operation"] == "DIG"
