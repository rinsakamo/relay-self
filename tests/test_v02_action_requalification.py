"""Actual Runtime requalification, using a dropped and reobserved same subject."""
import asyncio

from relay_v02.action_learning import ActionExperiment, ActionPrediction
from relay_v02.decision import EXPERIMENT_GOAL
from test_v02_a2 import until
from test_v02_action_learning_runtime import experiment_goals, open_questions, setup
from test_v02_b1_stop import started


def test_historical_prediction_requalifies_once_with_fresh_body_observation(tmp_path, monkeypatch):
    async def case():
        child, body, backend, journal = setup(tmp_path / "self", monkeypatch, model_mode="stale")
        stop, worker, session = await started(tmp_path / "self", backend, body)
        cap = session.execution.capability
        try:
            backend.armed = True
            await session.perception.wait_through(child.add_drop(50, 1, "water"))
            await asyncio.wait_for(backend.dispatched.wait(), 2)
            saved_drop = child.active_drop
            source, _, _ = backend.prompts[0]
            probe = source.action_refs[0][1]
            prediction = ActionPrediction(0, probe, 1)
            old_plan = ActionExperiment(source.ref.request_id, source.input_sequence, prediction)
            child.active_drop = None
            child.emit("move")
            await session.perception.wait_through(child.seq)
            backend.release_l2.set()
            await until(lambda: bool(open_questions(session)))
            assert open_questions(session)[0]["reason"] == "QUESTION_HISTORICAL"
            assert not experiment_goals(session)

            # Exercise the requalification boundary independently of the
            # SQLite implementation; integration tests compose its real index.
            cls = type(cap.memory)
            lookups = []
            def pending(_self, offered):
                lookups.append(offered)
                return (old_plan,) if offered == probe else ()
            monkeypatch.setattr(cls, "pending_action_revision", property(lambda _: 1), raising=False)
            monkeypatch.setattr(cls, "has_pending_action_experiments", property(lambda _: True), raising=False)
            monkeypatch.setattr(cls, "pending_action_experiments", pending, raising=False)
            backend.mode = "defer"

            # The same individual is observed again, but a hand-not-ready
            # sample must not reactivate a historical operation.
            child.active_drop = saved_drop
            child.hand = False
            child.emit("move")
            await session.perception.wait_through(child.seq)
            assert not experiment_goals(session) and not lookups
            child.hand = True
            child.emit("move")
            await session.perception.wait_through(child.seq)
            await until(lambda: backend.deferred)
            assert cap.goals[EXPERIMENT_GOAL].experiment == old_plan
            assert len(lookups) == 1 and not child.probes
            selections = len(backend.selects)
            for _ in range(25):
                child.emit("move")
                await session.perception.wait_through(child.seq)
            await asyncio.sleep(.05)
            assert len(lookups) == 1 and not child.probes
            assert len(backend.selects) == selections
            assert journal.ready()
        finally:
            stop.set()
            await asyncio.wait_for(worker, 3)
    asyncio.run(case())
