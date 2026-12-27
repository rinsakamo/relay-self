"""QUESTION action observations retain their exact, independently evidenced status."""

import json
import sqlite3
from dataclasses import replace

import pytest

from relay_v02.action_learning import ActionExperiment, ActionPrediction, ActionProbe, ActionWitness
from relay_v02.memory import ExperienceScope, memory
from relay_v02.plugins import Ref
from relay_v02.think import Hypothesis, QuestionInput, QuestionResult

SCOPE = ("self", "session", 1, ("minecraft:overworld", 1))
EXPERIENCE_SCOPE = ExperienceScope(*SCOPE[:3], *SCOPE[3])


def register(mem, label="one", *, operation="ACQUIRE", subject="wheat", delta=2, before=1, input_seq=4):
    probe = ActionProbe(operation, f"target:{label}", subject, before, SCOPE)
    prediction = ActionPrediction(0, probe, delta)
    ref = Ref(*SCOPE[:2], f"think:{label}", f"question:{label}")
    source = QuestionInput(ref, "goal", 1, input_seq, "{}", action_refs=(("act:1", probe),))
    result = QuestionResult(source, "不足を補えるか。", (Hypothesis("増えるかもしれない。", "観測で確かめる。"),),
                            action_prediction=prediction)
    question_id = mem.register_question(result)
    plan = ActionExperiment(question_id, input_seq, prediction)
    return plan, Ref(*SCOPE[:2], f"run:{label}", f"request:{label}")


def outcome(mem, plan, ref, witness, *, reason="OBSERVED_PICKUP"):
    return mem.verify_action_experiment(plan, ref, witness, reason=reason)


@pytest.mark.parametrize("actual,status", [(3, "SUPPORTED"), (2, "REFUTED"), (None, "UNDETERMINED")])
def test_action_experiment_records_only_one_actual_measurement(tmp_path, actual, status):
    with memory(tmp_path, "self", seed={}) as mem:
        plan, ref = register(mem)
        initial = mem.inspect(plan.question_id)["payload"]
        assert initial["epistemic_status"] == "HYPOTHETICAL"
        assert initial["result"]["hypotheses"][0]["status"] == "UNTESTED"
        assert initial["observation"]["action_prediction"] == json.loads(json.dumps(plan.prediction.record_view()))
        witness = ActionWitness(SCOPE, 5, 6, 7, 1, actual) if actual is not None else None
        verified = outcome(mem, plan, ref, witness, reason="OBSERVED_PICKUP" if witness else "UNCONFIRMED")
        assert verified["status"] == status
        final_question = mem.inspect(plan.question_id)
        hypothesis = final_question["payload"]["result"]["hypotheses"][0]
        assert hypothesis["status"] == status
        assert final_question["payload"]["epistemic_status"] == "HYPOTHETICAL"
        evidence = hypothesis["evidence"]
        matches = mem.action_verification_candidates(EXPERIENCE_SCOPE, (("ACQUIRE", "wheat"),))
        if witness:
            assert evidence["observed_delta"] == actual - 1
            assert evidence["before_sequence"] == 6 and evidence["observed_sequence"] == 7
            knowledge = mem.inspect(verified["knowledge_id"])
            assert knowledge["kind"] == "KNOWLEDGE"
            assert knowledge["payload"]["epistemic_status"] == "OBSERVED"
            assert knowledge["payload"]["verification_status"] == status
            assert knowledge["payload"]["evidence"] == evidence
            assert len(matches) == 1 and matches[0]["epistemic_status"] == "REMEMBERED"
            assert matches[0]["evidence_scope"] == "SINGLE_OBSERVED_ACTION"
            assert set(matches[0]) == {
                "record_id", "verification_status", "epistemic_status", "evidence_scope", "predicate",
                "operation", "subject", "before_count", "after_count", "expected_delta", "observed_delta",
                "observed_sequence", "observed_at",
            }
            assert matches[0]["observed_delta"] == actual - 1
            assert "target" not in matches[0] and "cell" not in matches[0]
        else:
            assert verified["knowledge_id"] is None and matches == ()
            assert "observed_delta" not in evidence and "observed_at" not in evidence
        # Replayed or competing terminal cannot overwrite the historical fact.
        assert outcome(mem, plan, ref, witness) is None
        assert mem.inspect(plan.question_id) == final_question
        mem.commit()
    with memory(tmp_path, "self") as mem:
        assert mem.inspect(plan.question_id) == final_question
        assert bool(mem.action_verification_candidates(EXPERIENCE_SCOPE, (("ACQUIRE", "wheat"),))) == (actual is not None)


def test_action_experiment_rejects_foreign_scope_and_changed_before_without_consuming_question(tmp_path):
    with memory(tmp_path, "self", seed={}) as mem:
        plan, ref = register(mem)
        witness = ActionWitness(SCOPE, 5, 6, 7, 1, 3)
        initial = mem.inspect(plan.question_id)
        variants = [
            (plan, replace(ref, self_id="other"), witness),
            (plan, replace(ref, session_id="other"), witness),
            (plan, replace(ref, run_id="think:one"), witness),
            (plan, replace(ref, request_id=plan.question_id), witness),
            (replace(plan, question_id="missing"), ref, witness),
            (replace(plan, input_sequence=3), ref, witness),
            (replace(plan, prediction=replace(plan.prediction, expected_delta=1)), ref, witness),
            (replace(plan, prediction=replace(plan.prediction, probe=replace(plan.probe, target="foreign"))), ref, witness),
            (plan, ref, replace(witness, scope=("self", "session", 2, SCOPE[3]))),
            (plan, ref, replace(witness, scope=(*SCOPE[:3], ("minecraft:overworld", 2)))),
            (plan, ref, replace(witness, issued_sequence=3)),
            (plan, ref, replace(witness, before_count=2)),
        ]
        for supplied, supplied_ref, supplied_witness in variants:
            assert outcome(mem, supplied, supplied_ref, supplied_witness) is None
            assert mem.inspect(plan.question_id) == initial
        assert outcome(mem, plan, ref, witness)["status"] == "SUPPORTED"


def test_action_recall_newer_refutation_remains_separate_and_exact_subject_scope(tmp_path):
    with memory(tmp_path, "self", seed={}) as mem:
        first, first_ref = register(mem, "first")
        earlier = outcome(mem, first, first_ref, ActionWitness(SCOPE, 5, 6, 7, 1, 3))
        before_fact = mem.inspect(earlier["knowledge_id"])
        second, second_ref = register(mem, "second", input_seq=8)
        newer = outcome(mem, second, second_ref, ActionWitness(SCOPE, 9, 10, 11, 1, 2))
        third, third_ref = register(mem, "third", operation="CRAFT", subject="oak_planks", input_seq=12)
        third_row = outcome(mem, third, third_ref, ActionWitness(SCOPE, 13, 14, 15, 1, 3))
        fourth, fourth_ref = register(mem, "fourth", subject="stick", input_seq=16)
        fourth_row = outcome(mem, fourth, fourth_ref, ActionWitness(SCOPE, 17, 18, 19, 1, 3))
        assert mem.inspect(earlier["knowledge_id"]) == before_fact
        assert mem.inspect(first.question_id)["payload"]["result"]["hypotheses"][0]["status"] == "SUPPORTED"
        wanted = (("ACQUIRE", "wheat"),)
        recalled = mem.action_verification_candidates(EXPERIENCE_SCOPE, wanted)
        assert [r["record_id"] for r in recalled] == [newer["knowledge_id"]]
        assert recalled[0]["verification_status"] == "REFUTED"
        assert mem.action_verification_knowledge(newer["knowledge_id"], EXPERIENCE_SCOPE, wanted) == recalled[0]
        assert mem.action_verification_knowledge(earlier["knowledge_id"], EXPERIENCE_SCOPE, wanted)["verification_status"] == "SUPPORTED"
        assert mem.action_verification_knowledge(newer["knowledge_id"], EXPERIENCE_SCOPE, (("CRAFT", "wheat"),)) is None
        assert mem.action_verification_knowledge(newer["knowledge_id"], EXPERIENCE_SCOPE, (("ACQUIRE", "stick"),)) is None
        assert mem.action_verification_knowledge("missing", EXPERIENCE_SCOPE, wanted) is None
        for scope in (replace(EXPERIENCE_SCOPE, self_id="other"),
                      replace(EXPERIENCE_SCOPE, session_id="other"),
                      replace(EXPERIENCE_SCOPE, body_epoch=9),
                      replace(EXPERIENCE_SCOPE, level="minecraft:the_nether"),
                      replace(EXPERIENCE_SCOPE, native_epoch=2)):
            assert mem.action_verification_candidates(scope, wanted) == ()
            assert mem.action_verification_knowledge(newer["knowledge_id"], scope, wanted) is None
        all_wanted = wanted + (("CRAFT", "oak_planks"), ("ACQUIRE", "stick"))
        assert [r["record_id"] for r in mem.action_verification_candidates(EXPERIENCE_SCOPE, all_wanted)] == [
            fourth_row["knowledge_id"], third_row["knowledge_id"],
        ]


def test_action_knowledge_and_question_update_roll_back_together(tmp_path):
    with memory(tmp_path, "self", seed={}) as mem:
        plan, ref = register(mem)
        initial = mem.inspect(plan.question_id)
        db = mem._db
        db.execute("CREATE TRIGGER fail_question BEFORE UPDATE ON records BEGIN SELECT RAISE(ABORT,'test'); END")
        with pytest.raises(sqlite3.Error):
            outcome(mem, plan, ref, ActionWitness(SCOPE, 5, 6, 7, 1, 3))
        assert mem.inspect(plan.question_id) == initial
        assert mem.inspect(f"{plan.question_id}:action-prediction:0") is None
        db.execute("DROP TRIGGER fail_question")
        assert outcome(mem, plan, ref, ActionWitness(SCOPE, 5, 6, 7, 1, 3))["status"] == "SUPPORTED"


def test_action_issue_can_share_question_input_frame_but_evidence_is_later(tmp_path):
    with memory(tmp_path, "self", seed={}) as mem:
        plan, ref = register(mem)
        assert outcome(mem, plan, ref, ActionWitness(SCOPE, 4, 5, 6, 1, 3))["status"] == "SUPPORTED"
