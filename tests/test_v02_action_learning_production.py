"""Action/Perception/Memory integration with independently supplied receipt fixtures."""
import asyncio

import pytest

from relay_v02.action_learning import ActionExperiment, ActionPrediction
from relay_v02.decision import Capability, Schema, Skill
from relay_v02.execution import Action
from relay_v02.memory import attributed_scope, memory
from relay_v02.observations import ObservedBlock, ObservedObjects
from relay_v02.perception import Frame, Perception, State
from relay_v02.plugins import ObservedReceipt, Ref
from relay_v02.think import Hypothesis, QuestionInput, QuestionResult
from test_v02_dream_experience_memory import event

LEVEL = "minecraft:overworld"
REF = Ref("self", "session", "production-run", "production-request")
QUESTION_REF = Ref("self", "session", "think-run", "think-request")


@pytest.mark.parametrize("operation,target,subject,before,after,reason", [
    ("TABLE_CRAFT", "craft:1:2:7:5:torch", "torch", 0, 4, "OBSERVED_TABLE_CRAFT"),
    ("DEPOSIT", "deposit:1:2:7:5:3:300:4:raw_iron:input", "raw_iron", 4, 0, "OBSERVED_DEPOSIT"),
    ("WITHDRAW", "withdraw:1:2:7:5:2:302:3:iron_ingot", "iron_ingot", 0, 3, "OBSERVED_WITHDRAWAL"),
    ("PLACE", f"{LEVEL}@1:1:64:0#dirt", "dirt", 3, 2, "OBSERVED_PLACEMENT"),
])
@pytest.mark.parametrize("mode", ["support", "refute", "unknown-after", "different-scope", "stale"])
def test_ordinary_production_hypothesis(tmp_path, operation, target, subject, before, after, reason, mode):
    async def case():
        p = Perception(REF.self_id, REF.session_id)
        cap = Capability(p, None)
        cap.operations = frozenset({operation})
        cap.exploration = Schema(cap.replace)
        menu = operation != "PLACE"

        def row(seq, count, *, terminal=False, epoch=1, marker=None):
            objects = ObservedObjects(LEVEL, epoch, (ObservedBlock(0, 64, 2, "stone"),), ())
            states = [
                State("BodyHealth", 20), State("BodyHunger", 20), State("Threat", 0),
                State("HandReady", 1), State("NearbyReady", 1), State("Stationary", 1),
            ]
            if menu:
                if count is not None:
                    states += [State("MenuStock", 1, "extended"),
                               State("MenuStock", 1, "furnace_menu"), State("MenuStock", count, subject)]
                if terminal:
                    states.append(State("MenuProof", 1, f"{REF.request_id}:after|{target}"))
                else:
                    states.append(State("MenuOffer", 1, target))
            else:
                states += [State("Inventory", count, subject), State("PlaceCell", int(terminal), target)]
            return Frame(REF.self_id, REF.session_id, seq, seq, tuple(states),
                         native_probe=marker, observed_objects=objects)

        assert p.receive(row(1, before))
        (probe,) = cap.action_probes()
        assert probe.subject == subject and probe.operation == operation
        prediction = ActionPrediction(0, probe, 0 if mode == "refute" else after-before)
        source = QuestionInput(QUESTION_REF, "curiosity", 1, 1, "{}", action_refs=(("act:1", probe),))
        reply = QuestionResult(source, "What changes?", (Hypothesis("Measured change", "Delta"),),
                               action_prediction=prediction)

        class Body:
            native_session = "native"
            calls = 0

            async def operate(self, op, selected, ref):
                assert (op, selected, ref) == (operation, target, REF)
                self.calls += 1
                assert p.receive(row(2, before, marker=f"{ref.request_id}:before"))
                assert p.receive(row(4, None if mode == "unknown-after" else after, terminal=True,
                                     epoch=2 if mode == "different-scope" else 1,
                                     marker=f"{ref.request_id}:after:0"))
                return ObservedReceipt(ref, 4, reason, operation, target, self.native_session,
                                       2, 3, None, "SUCCESS")

        body = Body()
        with memory(tmp_path, REF.self_id, seed={}) as mem:
            question = mem.register_question(reply)
            plan = ActionExperiment(question, 1, prediction)
            skill = Skill(operation, operation, "MenuOffer" if menu else "PlaceCell", target)
            if mode == "stale":
                assert p.receive(row(2, before + 1))
            result = await Action(body, cap).run(skill, REF, experiment=plan)
            if mode == "stale":
                assert body.calls == 0 and result.action_witness is None
                return
            assert body.calls == 1
            if mode in {"support", "refute"}:
                assert result.terminal_observed and result.action_witness.delta == after-before
            else:
                assert result.action_witness is None
            verification = mem.verify_action_experiment(plan, REF, result.action_witness, reason=result.reason)
            expected = {"support": "SUPPORTED", "refute": "REFUTED"}.get(mode, "UNDETERMINED")
            assert verification["status"] == expected
            assert bool(verification["knowledge_id"]) == (expected != "UNDETERMINED")
            if verification["knowledge_id"]:
                scope = attributed_scope(p, probe.scope)
                # Relevance gate: exact operation and item, not a generic success assertion.
                facts = mem.action_verification_candidates(scope, ((operation, subject),))
                assert facts[0]["observed_delta"] == after-before
                assert not mem.action_verification_candidates(scope, (("CRAFT", "unrelated"),))
                if menu:
                    item = event(scope, skill=operation, reason=reason, target=target,
                                 evidence={"before": 2, "ack": 3, "after": 4})
                    item["payload"].update(hypothesis_verification=verification,
                                           run_id=REF.run_id, request_id=REF.request_id)
                    mem._store(item, scope)
                mem.commit()
        if mode in {"support", "refute"}:
            with memory(tmp_path, REF.self_id) as restored:
                assert restored.action_verification_candidates(scope, ((operation, subject),))[0]["observed_delta"] == after-before
                if menu:
                    remembered = restored.dream_candidates("later", 1)[0].view()
                    assert remembered["facts"]["observed_delta"] == after-before
                    assert remembered["target"]["item"] == subject
                    if operation == "DEPOSIT":
                        assert remembered["target"]["transfer_role"] == "input"

    asyncio.run(case())



def test_effect_terminal_close_only_menu_stock_is_measured_without_new_offer():
    from types import SimpleNamespace

    from adapters.mineflayer.v02_menu import decode_menu, menu_states
    from test_v02_generic_production_menu import plain
    from test_v02_menu_extended import IDS, craft_table

    ids = IDS | {"cobblestone_wall": 300}
    before = craft_table(2, 5, material="cobblestone", count=12)
    after = craft_table(3, 6, material="cobblestone", count=6)
    after["slots"][11] = plain(300, 6)
    recipe = dict(name="cobblestone_wall", inputs=[dict(slot=i, id=ids["cobblestone"], count=1)
                                                  for i in range(1, 7)],
                  output_id=300, produced=6, loaded=True)
    target = "craft:1:2:7:5:cobblestone_wall"
    proof = dict(witness="req:before", effect="menu_craft", target=target,
                 before=before, after=after, closed=None, recipe=recipe)
    menu = decode_menu(dict(offers=["close:1:2:7"], lease=after, proof=proof, window_open=True,
                            stock_ids=ids, recipe_offers=[]), extended=True)
    actor = SimpleNamespace(entity_id=before["actor"])
    row = SimpleNamespace(snapshot=SimpleNamespace(menu=menu, actor=actor), request_id="req:after:1")
    states = tuple(menu_states(row))
    assert State("MenuStock", 6, "cobblestone_wall") in states
    assert {s.subject for s in states if s.type == "MenuOffer"} == {"close:1:2:7"}
    assert State("MenuProof", 1, "req:after|" + target) in states
    row.request_id = "other:after:1"
    states = tuple(menu_states(row))
    assert State("MenuStock", 6, "cobblestone_wall") not in states
    assert not any(s.type == "MenuProof" for s in states)
