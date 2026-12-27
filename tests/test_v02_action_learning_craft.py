"""Independent Action/Perception/witness CRAFT test; no Minecraft or model."""

import asyncio

import pytest

from relay_v02.action_learning import ActionExperiment, ActionPrediction
from relay_v02.decision import Capability, Schema, Skill
from relay_v02.execution import Action
from relay_v02.memory import memory
from relay_v02.observations import ObservedBlock, ObservedObjects
from relay_v02.perception import Frame, Perception, State
from relay_v02.plugins import ObservedReceipt, Ref
from relay_v02.think import Hypothesis, QuestionInput, QuestionResult

LEVEL = "minecraft:overworld"
REF = Ref("self", "session", "craft-run", "craft-request")
QUESTION_REF = Ref("self", "session", "think-run", "think-request")
SKILL = Skill("CRAFT", "CRAFT", "CraftReady", "oak_planks")


def frame(seq, logs, planks, *, marker=None, epoch=1):
    objects = ObservedObjects(LEVEL, epoch, (ObservedBlock(0, 64, 2, "stone"),), ()) if epoch else None
    return Frame(REF.self_id, REF.session_id, seq, seq, (
        State("BodyHealth", 20), State("BodyHunger", 20), State("Threat", 0),
        State("HandReady", 1), State("NearbyReady", 1), State("CraftReady", int(logs > 0)), State("CraftReady", int(logs > 0), "oak_planks"),
        State("Inventory", logs, "oak_log"), State("Inventory", planks, "oak_planks"),
    ), native_probe=marker, observed_objects=objects)


class CraftBody:
    native_session = "native"

    def __init__(self, perception, mode):
        self.perception, self.mode = perception, mode
        self.calls = 0

    async def operate(self, operation, target, ref):
        assert (operation, target, ref) == ("CRAFT", "oak_planks", REF)
        self.calls += 1
        count = 1 if self.mode == "changed-before" else 0
        assert self.perception.receive(frame(2, 1, count, marker=f"{ref.request_id}:before"))
        marker = "other:after:0" if self.mode == "foreign-after" else f"{ref.request_id}:after:0"
        epoch = None if self.mode == "missing-scope" else 2 if self.mode == "changed-scope" else 1
        assert self.perception.receive(frame(4, 0, count+4, marker=marker, epoch=epoch))
        return ObservedReceipt(ref, 4, "OBSERVED_CRAFT", operation, target, self.native_session,
                               2, 3, None, "SUCCESS")


@pytest.mark.parametrize("mode", ["positive", "changed-before", "foreign-after", "missing-scope", "changed-scope", "stale"])
def test_actual_craft_action_requires_scoped_independent_inventory_witness(tmp_path, mode):
    async def case():
        p = Perception(REF.self_id, REF.session_id)
        cap = Capability(p, None)
        cap.operations = frozenset({"CRAFT"})
        cap.exploration = Schema(cap.replace)
        assert p.receive(frame(1, 1, 0))
        (probe,) = cap.action_probes()
        assert (probe.operation, probe.target, probe.subject, probe.before) == ("CRAFT", "oak_planks", "oak_planks", 0)
        prediction = ActionPrediction(0, probe, 4)
        source = QuestionInput(QUESTION_REF, "curiosity", 1, 1, "{}", action_refs=(("act:1", probe),))
        reply = QuestionResult(source, "How many?", (Hypothesis("Four planks", "Delta +4"),),
                               action_prediction=prediction)
        with memory(tmp_path, REF.self_id, seed={}) as mem:
            question = mem.register_question(reply)
            plan = ActionExperiment(question, 1, prediction)
            if mode == "stale":
                assert p.receive(frame(2, 1, 1))
            body = CraftBody(p, mode)
            outcome = await Action(body, cap).run(SKILL, REF, experiment=plan)
            if mode == "stale":
                assert outcome.outcome is None and outcome.reason == "STALE_EXPERIMENT"
                assert body.calls == 0 and outcome.action_witness is None
                assert mem.inspect(question)["payload"]["result"]["hypotheses"][0]["status"] == "UNTESTED"
                return
            assert body.calls == 1 and outcome.ref == REF
            assert outcome.terminal_observed and outcome.reason == "OBSERVED_CRAFT"
            witness = outcome.action_witness
            if mode == "positive":
                assert (witness.scope, witness.issued_sequence, witness.before_sequence,
                        witness.after_sequence, witness.before_count, witness.after_count, witness.delta) == (
                    probe.scope, 1, 2, 4, 0, 4, 4,
                )
            else:
                assert witness is None
            result = mem.verify_action_experiment(plan, REF, witness, reason=outcome.reason)
            assert result["status"] == ("SUPPORTED" if mode == "positive" else "UNDETERMINED")
            hypothesis = mem.inspect(question)["payload"]["result"]["hypotheses"][0]
            assert hypothesis["status"] == result["status"]
            if mode == "positive":
                fact = mem.inspect(result["knowledge_id"])["payload"]["evidence"]
                assert (fact["operation"], fact["subject"], fact["observed_delta"]) == ("CRAFT", "oak_planks", 4)
            else:
                assert result["knowledge_id"] is None and "observed_delta" not in hypothesis["evidence"]

    asyncio.run(case())
