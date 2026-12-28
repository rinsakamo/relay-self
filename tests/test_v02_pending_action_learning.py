"""Persisted typed intent is an indexed condition, not execution authority."""
from dataclasses import replace

from relay_v02.action_learning import ActionPrediction, ActionProbe, ActionWitness, OutcomeWitness
from relay_v02.memory import _PENDING_QUERY, _probe_query_values, memory
from relay_v02.plugins import Ref
from relay_v02.think import Hypothesis, QuestionInput, QuestionResult

SCOPE = ("self", "session", 1, ("level", 1))


def _register(mem, probe, *, name="q", historical=False):
    prediction = ActionPrediction(0, probe, 1)
    source = QuestionInput(Ref(*SCOPE[:2], name + "run", name), "goal", 1, 4, "{}",
                           action_refs=(("act:1", probe),))
    reply = QuestionResult(source, "q", (Hypothesis("claim", "prediction"),),
                           action_prediction=None if historical else prediction)
    mem.register_question(reply, **({"historical_reason": "OBSERVATION_UNSAMPLED",
                                     "deferred_prediction": prediction} if historical else {}))


def test_deferred_semantic_rebind_and_index(tmp_path):
    prior = ActionProbe("MOVE", "old", "route", 0, SCOPE, "ACTION_OBSERVED_OUTCOME",
                        (2, 63, 4), "basis", (1, 0))
    fresh = replace(prior, target="new")
    with memory(tmp_path, "self", seed={}) as mem:
        assert not mem.has_pending_action_experiments
        _register(mem, prior, historical=True)
        assert mem.has_pending_action_experiments and mem.pending_action_revision == 1
        saved = mem.inspect("q")["payload"]["observation"]
        assert "action_prediction" not in saved and "deferred_action_prediction" in saved
        for variant in (replace(fresh, cell=(3, 63, 4)), replace(fresh, basis="other"),
                        replace(fresh, heading=(0, 1)), replace(fresh, scope=(*SCOPE[:2], 2, SCOPE[3]))):
            assert not mem.pending_action_experiments(variant)
        # A large unrelated set cannot crowd out the exact indexed condition.
        for i in range(1200):
            _register(mem, replace(prior, cell=(i+10, 63, 4)), name=f"other{i}")
        query_plan = mem._db.execute("EXPLAIN QUERY PLAN " + _PENDING_QUERY,
                                     _probe_query_values(fresh)).fetchall()
        assert any("SEARCH" in str(row) and "pending_action_exact" in str(row) for row in query_plan)
        assert len(mem.pending_action_experiments(fresh)) == 1
        plan = mem.pending_action_experiments(fresh)[0]
        assert plan.probe == fresh and plan.question_id == "q"
        mem.commit()
    with memory(tmp_path, "self") as mem:
        assert mem.has_pending_action_experiments
        plan = mem.pending_action_experiments(fresh)[0]
        ref = Ref(*SCOPE[:2], "action-run", "action")
        fact = mem.verify_action_experiment(plan, ref, OutcomeWitness(SCOPE, 6, 8, 1),
                                            reason="DESTINATION_ARRIVED")
        assert fact["status"] == "SUPPORTED"
        assert not mem.pending_action_experiments(fresh)
        assert mem.verify_action_experiment(plan, ref, OutcomeWitness(SCOPE, 6, 8, 1),
                                            reason="DESTINATION_ARRIVED") is None


def test_inventory_predicate_exact_target_count_and_refutation(tmp_path):
    probe = ActionProbe("ACQUIRE", "subject:1:5", "wheat", 1, SCOPE)
    with memory(tmp_path, "self", seed={}) as mem:
        _register(mem, probe)
        assert not mem.pending_action_experiments(replace(probe, target="subject:1:6"))
        assert not mem.pending_action_experiments(replace(probe, before=2))
        plan, = mem.pending_action_experiments(probe)
        ref = Ref(*SCOPE[:2], "action-run", "action")
        assert mem.verify_action_experiment(plan, ref, ActionWitness(SCOPE, 2, 3, 4, 1, 3),
                                            reason="OBSERVED_PICKUP") is None
        assert mem.verify_action_experiment(plan, ref, ActionWitness(SCOPE, 5, 6, 7, 1, 3),
                                            reason="OBSERVED_PICKUP")["status"] == "REFUTED"
        assert not mem.has_pending_action_experiments
        assert mem.pending_action_revision == 2


def test_deferred_fresh_target_ordinary_dream_projection(tmp_path):
    import json

    from relay_v02.memory import ExperienceScope
    from test_v02_dream_experience_memory import event

    original = ActionProbe("DIG", "old", "dirt", 0, SCOPE, "ACTION_OBSERVED_OUTCOME", (2, 63, 4))
    fresh = replace(original, target="new")
    scope = ExperienceScope(*SCOPE[:3], *SCOPE[3])
    with memory(tmp_path, "self", seed={}) as mem:
        _register(mem, original, historical=True)
        plan, = mem.pending_action_experiments(fresh)
        link = mem.verify_action_experiment(plan, Ref(*SCOPE[:2], "run", "request"),
                                            OutcomeWitness(SCOPE, 5, 8, 1), reason="OBSERVED_BLOCK_REMOVAL")
        item = event(scope, skill="DIG", reason="OBSERVED_BLOCK_REMOVAL", target="new",
                     evidence={"before": 6, "ack": 7, "after": 8})
        item["payload"].update(run_id="run", request_id="request", before_sequence=5, after_sequence=8,
                               ordinary_hypothesis_verification=[link])
        mem._store(item, scope)
        actual, = mem.dream_candidates("review", 1)
        assert actual.view()["facts"]["local_action_verification"]["cell"] == original.cell
        saved = mem.inspect(link["knowledge_id"])["payload"]
        tampered = dict(saved, evidence=dict(saved["evidence"], action_probe=dict(
            saved["evidence"]["action_probe"], target="another")))
        mem._db.execute("UPDATE records SET payload=? WHERE id=?", (json.dumps(tampered), link["knowledge_id"]))
        assert "local_action_verification" not in dict(mem.dream_candidates("review", 1)[0].facts)


def test_ordinary_inventory_dream_requires_matching_target_and_witness(tmp_path):
    from relay_v02.memory import ExperienceScope
    from test_v02_dream_experience_memory import event

    probe = ActionProbe("ACQUIRE", "subject:1:5", "wheat", 1, SCOPE)
    scope = ExperienceScope(*SCOPE[:3], *SCOPE[3])
    with memory(tmp_path, "self", seed={}) as mem:
        _register(mem, probe, historical=True)
        plan, = mem.pending_action_experiments(probe)
        link = mem.verify_action_experiment(plan, Ref(*SCOPE[:2], "run", "request"),
                                            ActionWitness(SCOPE, 5, 6, 8, 1, 2), reason="OBSERVED_PICKUP")
        for target in (probe.target, "subject:1:6"):
            item = event(scope, skill="PICKUP", reason="OBSERVED_PICKUP", target=target,
                         evidence={"before": 6, "ack": None, "after": 8})
            item["payload"].update(run_id="run", request_id="request", ordinary_hypothesis_verification=[link])
            mem._store(item, scope)
        rows = mem.dream_candidates("review", 1)
        assert sum(e.view().get("facts", {}).get("observed_delta") == 1 for e in rows) == 1
