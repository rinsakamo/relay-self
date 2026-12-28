"""Independent CPU Runtime checks for retained predictions and incidental evidence."""
import asyncio
import json

import pytest

from relay_v02.action_learning import ActionPrediction
from relay_v02.memory import attributed_scope, memory
from relay_v02.storage import restore
from relay_v02.think import Hypothesis, QuestionInput, QuestionResult
from test_v02_a2 import until
from test_v02_action_learning_runtime import (
    ITEM,
    experiment_goals,
    open_questions,
    pickups,
    setup,
)
from test_v02_b1_stop import started


def test_historical_prediction_reenters_only_with_same_fresh_observation(tmp_path, monkeypatch):
    async def case():
        child, body, backend, journal = setup(tmp_path / "self", monkeypatch, model_mode="stale")
        stop, worker, session = await started(tmp_path / "self", backend, body)
        try:
            backend.armed = True
            await session.perception.wait_through(child.add_drop(50, 1, "water"))
            await asyncio.wait_for(backend.dispatched.wait(), 2)
            old_drop = child.active_drop
            child.active_drop = None
            child.emit("move")
            await session.perception.wait_through(child.seq)
            backend.release_l2.set()
            await until(lambda: bool(open_questions(session)))
            first = open_questions(session)[0]
            assert first["reason"] == "QUESTION_HISTORICAL"
            qid = first["question_id"]
            assert not experiment_goals(session) and not child.probes
            assert session.memory.inspect(qid)["payload"]["result"]["hypotheses"][0]["status"] == "UNTESTED"
            # Another entity with the same material does not revive a prediction
            # about this exact individual.
            child.active_drop = (old_drop[0] + 1, child.seq + 1, 1)
            child.emit("move")
            await session.perception.wait_through(child.seq)
            assert not experiment_goals(session)
            # A new positive observation of the original individual is current
            # evidence; no historic execution token should be reused.
            child.active_drop = old_drop
            child.emit("move")
            await session.perception.wait_through(child.seq)
            await until(lambda: bool(pickups(session)))
            record = session.memory.inspect(qid)["payload"]
            assert record["result"]["hypotheses"][0]["status"] == "SUPPORTED"
            assert child.actual_collections == [(old_drop[0], old_drop[1], 0, 1)]
            assert journal.ready()
        finally:
            backend.release_l2.set()
            stop.set()
            await asyncio.wait_for(worker, 3)
    asyncio.run(case())


@pytest.mark.parametrize(("actual", "status", "body_mode"), [(1, "SUPPORTED", "normal"), (3, "REFUTED", "normal"), (1, "UNTESTED", "wrong-proof"), (1, "UNTESTED", "unknown-after")])
def test_ordinary_pickup_observes_prior_prediction_without_selecting_test(tmp_path, monkeypatch, actual, status, body_mode):
    async def case():
        child, body, backend, journal = setup(tmp_path / "self", monkeypatch, body_mode=body_mode)
        offered, release = asyncio.Event(), asyncio.Event()
        chosen = []
        orig_select = backend.select
        use_ordinary = False
        async def select(prompt, identifiers):
            data = json.loads(prompt)
            options = data["options"]
            if use_ordinary and not chosen:
                for key in identifiers:
                    row = options[key]
                    if (isinstance(row, dict) and row["skill"]["skill_id"] == "PICKUP"
                            and row.get("action_test") is None):
                        chosen.append(row)
                        offered.set()
                        await release.wait()
                        return key
            return await orig_select(prompt, identifiers)
        backend.select = select
        stop, worker, session = await started(tmp_path / "self", backend, body)
        try:
            use_ordinary = True
            await session.perception.wait_through(child.add_drop(50, actual, "water"))
            await asyncio.wait_for(offered.wait(), 2)
            cap = session.execution.capability
            probe = next(p for p in cap.action_probes() if p.operation == "ACQUIRE" and p.subject == ITEM)
            seq = cap.perception.body_sequence
            source = QuestionInput(session.execution._ref(), chosen[0]["goal_id"], seq, seq, "{}",
                                   action_refs=(("act:1", probe),))
            reply = QuestionResult(source, "取得量を考える", (Hypothesis("一つ増える", "差+1"),),
                                   action_prediction=ActionPrediction(0, probe, 1))
            cap.memory.register_question(reply)
            # The actual menu/decision is already the ordinary skill, not a TEST.
            assert not experiment_goals(session)
            assert chosen[0].get("action_test") is None
            release.set()
            await until(lambda: bool(pickups(session)))
            record = cap.memory.inspect(source.ref.request_id)["payload"]
            if status == "UNTESTED":
                assert record["result"]["hypotheses"][0]["status"] in ("UNTESTED", "UNDETERMINED")
                assert cap.memory.inspect(source.ref.request_id + ":action-prediction:0") is None
            else:
                assert record["result"]["hypotheses"][0]["status"] == status
                scope = attributed_scope(session.perception, cap.motive_scope())
                recalled = cap.memory.action_verification_candidates(scope, (("ACQUIRE", ITEM),))
                assert recalled[0]["record_id"] == source.ref.request_id + ":action-prediction:0"
                assert recalled[0]["observed_delta"] == actual
            assert child.actual_collections[-1][2:] == (0, actual)
            assert journal.ready()
        finally:
            release.set()
            stop.set()
            await asyncio.wait_for(worker, 3)
        if status != "UNTESTED":
            saved = restore(tmp_path / "self")
            with memory(tmp_path / "self", saved.self_id) as db:
                experience = next(e for e in db.dream_candidates("after-ordinary-pickup", saved.generation)
                                  if e.skill == "PICKUP")
                assert dict(experience.target) == {"item": ITEM}
                assert dict(experience.facts) == {"inventory_before": 0, "inventory_after": actual,
                                                  "observed_delta": actual}
    asyncio.run(case())
