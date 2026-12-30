"""Attributed external guidance changes only bounded QUESTION/Will input, not authority."""
import asyncio
import json
from dataclasses import replace

import pytest

from relay_v02.action_learning import ActionExperiment, ActionPrediction
from relay_v02.calibration import question_calibration_inputs
from relay_v02.decision import Capability, Schema
from relay_v02.execution import Action
from relay_v02.llama_think import question_payload
from relay_v02.memory import attributed_scope, memory
from relay_v02.perception import Perception
from relay_v02.plugins import Ref
from relay_v02.think import Hypothesis, QuestionInput, QuestionResult, parse_question
from relay_v02.will import WILL_GOAL
from test_v02_action_learning_craft import QUESTION_REF, REF, SKILL, CraftBody, frame
from test_v02_external_knowledge_memory import DOMAIN, claim
from test_v02_long_goal_candidate import setup
from test_v02_will_schema import wire


def test_actual_context_external_guidance_only_at_full_l2(monkeypatch, tmp_path):
    cap, ctx, feed = setup(tmp_path)
    p = cap.perception
    cap.question_enabled = True
    with memory(tmp_path / "self", p.self_id) as mem:
        cap.memory = mem
        mem.knowledge_domain = DOMAIN
        for hunger in (20, 10, 20, 10, 20):
            feed(hunger=hunger)
            cap.note_motive_frame(p.body_frame)
        opening = cap.curiosity_question(WILL_GOAL)
        assert opening is not None
        ref = Ref(p.self_id, p.session_id, "run", "request")
        # The maximum *measured representative* structured input may be
        #  smaller than general THINK. Verify the real model input can still
        #  receive one relevant hint under a fitted structured envelope.
        fitted = max(len(row.prompt) for row in question_calibration_inputs() if row.structured_output)
        baseline = ctx.compile_question(opening, ref, fitted)
        assert baseline.will_enabled and not baseline.external_knowledge_refs
        l1 = ctx.compile(4096)
        relevant, other, unrelated = mem.import_external_knowledge([
            claim(text="A player suggested checking a food supply.", subjects=["bread"]),
            claim(domain="other:1"), claim(subject="unrelated", topic="unrelated"),
        ])
        calls = []
        actual_lookup = mem.retrieve_external_knowledge

        def lookup(*args):
            calls.append(args)
            return actual_lookup(*args)

        monkeypatch.setattr(mem, "retrieve_external_knowledge", lookup)
        assert ctx.compile(4096) == l1 and not calls
        assert ctx.think_input_fits(opening) and not calls
        source = ctx.compile_question(opening, ref, fitted)
        assert len(calls) == 1 and source.external_knowledge_refs == (relevant,)
        d = json.loads(source.prompt)
        assert d["external_knowledge"][0]["epistemic_status"] == "REMEMBERED"
        assert d["external_knowledge"][0]["verification"] == "UNVERIFIED"
        assert len(source.prompt) <= fitted and other not in source.prompt and unrelated not in source.prompt
        assert source.action_refs == baseline.action_refs and source.long_goal_options == baseline.long_goal_options
        assert not source.knowledge_refs and source.will_enabled and source.presented_ids == baseline.presented_ids
        assert not ctx.compile_question(opening, ref, 4096, minimum=True).external_knowledge_refs
        assert len(calls) == 1
        assert "attributed advice" in question_payload(source, model="fixture", max_tokens=256)["messages"][0]["content"]
        assert parse_question(source, wire("I want a food supply")) is not None
        answer = json.loads(wire("I want a food supply"))
        answer["understanding_delta"] = {"knowledge_id": relevant, "changes": [
            {"op": "ADD", "text": "I have observed a result", "lenses": ["WORLD"], "epistemic_status": "REMEMBERED"}
        ]}
        forged = parse_question(source, json.dumps(answer))
        assert forged is None or not forged.changes
        with pytest.raises(ValueError, match="external knowledge"):
            replace(source, external_knowledge_refs=(other,))
        with pytest.raises(ValueError, match="external knowledge"):
            replace(source, knowledge_refs=(relevant,))
        mem.knowledge_domain = "other:1"
        assert ctx.compile_question(opening, ref, 4096).external_knowledge_refs == (other,)
        mem.knowledge_domain = None
        assert not ctx.compile_question(opening, ref, 4096).external_knowledge_refs
        # No lexicographic food-registry truncation. This purpose is broad,
        # no food action is presently qualified, and an unseen salmon method
        # can still be related by the purpose itself.
        mem.knowledge_domain = DOMAIN
        ident, = mem.import_external_knowledge([claim("z_salmon", text="A distinct salmon food method.")])
        monkeypatch.setattr(cap, "classified", lambda topic: tuple(f"food_{n:02d}" for n in range(40)) + ("z_salmon",)
                            if topic == "Food" else ())
        reopened = ctx.compile_question(opening, ref, 4096)
        assert ident in reopened.external_knowledge_refs


@pytest.mark.parametrize("mode", ["positive", "foreign-after", "changed-before", "changed-scope", "stale"])
def test_real_action_independent_evidence_never_promotes_untested_advice(tmp_path, mode):
    async def case():
        p = Perception(REF.self_id, REF.session_id)
        cap = Capability(p, None)
        cap.operations = frozenset({"CRAFT"})
        cap.exploration = Schema(cap.replace)
        assert p.receive(frame(1, 1, 0))
        (probe,) = cap.action_probes()
        with memory(tmp_path, REF.self_id, seed={}) as mem:
            cap.memory = mem
            mem.knowledge_domain = DOMAIN
            prediction = dict(operation="CRAFT", subject="oak_planks", predicate="ACTION_INVENTORY_DELTA",
                              before=0, expected_delta=4, recipe_id="craft:oak_planks")
            positive, negative = mem.import_external_knowledge([
                claim("oak_planks", prediction=prediction),
                claim("oak_planks", text="A conflicting report", prediction=dict(prediction, expected_delta=3)),
            ])
            scope = attributed_scope(p, cap.motive_scope())
            offered = mem.retrieve_external_knowledge(DOMAIN, scope, "material", ("oak_planks",))
            assert {row["record_id"] for row in offered} == {positive, negative}
            source = QuestionInput(QUESTION_REF, "curiosity", 1, 1,
                                   json.dumps({"external_knowledge": offered}),
                                   action_refs=(("act:1", probe),),
                                   external_knowledge_refs=tuple(row["record_id"] for row in offered))
            response = QuestionResult(source, "How many?", (Hypothesis("Test", "Delta +4"),),
                                      action_prediction=ActionPrediction(0, probe, 4))
            question = mem.register_question(response)
            plan = ActionExperiment(question, 1, response.action_prediction)
            if mode == "stale":
                assert p.receive(frame(2, 1, 1))
            result = await Action(CraftBody(p, mode), cap).run(SKILL, REF, experiment=plan)
            if mode != "stale":
                mem.verify_action_experiment(plan, REF, result.action_witness, reason=result.reason)
            for record, expected in ((positive, "SUPPORTED"), (negative, "REFUTED")):
                row = mem.inspect(record)["payload"]
                assert row["verification_status"] == "UNVERIFIED" and row["epistemic_status"] == "REMEMBERED"
                if mode == "positive":
                    assert row["latest_check"]["status"] == expected
                    assert row["latest_check"]["observed_delta"] == 4
                else:
                    assert "latest_check" not in row
    asyncio.run(case())
