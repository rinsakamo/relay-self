"""Actual Action receipt to selective historical production/equipment review."""
import asyncio
from dataclasses import replace

import pytest

from relay_v02.decision import Capability, Schema, Skill
from relay_v02.execution import Action
from relay_v02.memory import ExperienceScope, memory
from relay_v02.observations import ObservedBlock, ObservedObjects
from relay_v02.observed_effects import measured_effect
from relay_v02.perception import Frame, Perception, State
from relay_v02.plugins import ObservedReceipt, Ref
from relay_v02.prerequisites import ProductionRule
from test_v02_dream_experience_memory import event

LEVEL = "minecraft:overworld"
REF = Ref("self", "session", "run", "req")
SCOPE = ExperienceScope("self", "session", 0, LEVEL, 1)
TARGET = "craft:1:2:7:5:torch"
RULE = ProductionRule("table:torch", "TABLE_CRAFT", "torch", (("coal", 1), ("stick", 1)), 4)


@pytest.mark.parametrize("mode", ["success", "wrong-count", "unknown", "new-scope", "wrong-probe"])
@pytest.mark.parametrize("variant", [False, True])
def test_menu_action_ordinary_readback_multimaterial(tmp_path, mode, variant):
    target = TARGET + "~4-201-1-303-1" if variant else TARGET
    rule = replace(RULE, rule_id="table:torch#4-201-1-303-1") if variant else RULE
    other = ProductionRule("table:torch#4-202-1-303-1", "TABLE_CRAFT", "torch", (("charcoal", 1), ("stick", 1)), 4)

    async def case():
        p = Perception("self", "session")
        cap = Capability(p, None)
        cap.operations = frozenset({"TABLE_CRAFT"})
        cap.exploration = Schema(cap.replace)

        def frame(seq, *, after=False, probe=None):
            counts = {"coal": 2, "stick": 3, "torch": 0}
            if after:
                counts = {"coal": 1, "stick": 2, "torch": 4}
                if mode == "wrong-count":
                    counts["stick"] = 3
                if mode == "unknown":
                    del counts["stick"]
            states = [
                State("BodyHealth", 20), State("BodyHunger", 20), State("Threat", 0),
                State("HandReady", 1), State("NearbyReady", 1), State("Stationary", 1),
                State("MenuStock", 1, "extended"),
                *(State("MenuStock", n, k) for k, n in counts.items()),
                State("MenuProof", 1, "req:after|" + target) if after else State("MenuOffer", 1, target),
            ]
            epoch = 2 if after and mode == "new-scope" else 1
            return Frame("self", "session", seq, seq, tuple(states), native_probe=probe,
                         observed_objects=ObservedObjects(LEVEL, epoch, (ObservedBlock(0, 64, 2, "stone"),), ()),
                         production_rules=(rule, other) if variant else (rule,))

        assert p.receive(frame(1))

        class Body:
            native_session = "native"

            async def operate(self, *_):
                assert p.receive(frame(2, probe="req:before"))
                assert p.receive(frame(4, after=True, probe="other:after:0" if mode == "wrong-probe" else "req:after:0"))
                return ObservedReceipt(REF, 4, "OBSERVED_TABLE_CRAFT", "TABLE_CRAFT",
                                       target, self.native_session, 2, 3, None, "SUCCESS")

        if mode == "wrong-probe":
            with pytest.raises(ValueError, match="invalid current menu observation"):
                await Action(Body(), cap).run(Skill("TABLE_CRAFT", "TABLE_CRAFT", "MenuOffer", target), REF)
            return
        result = await Action(Body(), cap).run(Skill("TABLE_CRAFT", "TABLE_CRAFT", "MenuOffer", target), REF)
        proof = measured_effect("TABLE_CRAFT", target, result.evidence)
        if mode != "success":
            assert proof is None
            return
        assert result.terminal_observed and proof["ingredients"] == [["coal", 1], ["stick", 1]]
        if variant:
            assert measured_effect("TABLE_CRAFT", TARGET + "~4-202-1-303-1", result.evidence) is None
        # Record via Memory's normal attributed event path; the direct Action
        # path above supplies actual observed quantities, not a crafted receipt claim.
        with memory(tmp_path, "self", seed={}) as db:
            row = event(SCOPE, skill="TABLE_CRAFT", target=target,
                        reason="OBSERVED_TABLE_CRAFT", evidence=result.evidence)
            row["payload"]["material_evidence"] = dict(scope=SCOPE.key, operation="TABLE_CRAFT", target=target)
            rid = f'{SCOPE.session_id}:{row["event_id"]}'
            db._store(row, SCOPE)
            offered = db.classification_offer(rid, SCOPE)
            assert offered.subject == "coal"
            assert db.accept_material_classification(offered, offered, SCOPE) == "APPLIED"
            offered = db.classification_offer(rid, SCOPE)
            assert offered.subject == "stick"
            assert db.accept_material_classification(offered, offered, SCOPE) == "APPLIED"
            assert db.classification_offer(rid, SCOPE) is None
            assert db.material_evidence(rid, replace(SCOPE, native_epoch=2)) is None
            db.commit()
        with memory(tmp_path, "self") as db:
            assert db.classify("coal") == db.classify("stick") == "Material"
            review = db.dream_candidates("restored", 0)[0].view()
            assert review["target"] == {"product": "torch"}
            assert review["facts"]["ingredients"] == (("coal", 2, 1), ("stick", 3, 2))
            assert review["scope_relationship"] == "PAST_SESSION_CURRENT_WORLD_BODY_UNKNOWN"
    asyncio.run(case())


@pytest.mark.parametrize("operation,reason,target,data", [
    ("DEPOSIT", "OBSERVED_DEPOSIT", "deposit:1:2:7:5:3:300:4:raw_iron:input",
     {"menu_measurement": dict(item="raw_iron", before=5, after=1, role="input")}),
    ("WITHDRAW", "OBSERVED_WITHDRAWAL", "withdraw:1:2:7:5:2:302:3:iron_ingot",
     {"menu_measurement": dict(item="iron_ingot", before=1, after=4, role="output")}),
    ("USE", "OBSERVED_EQUIPPED", "head:leather_helmet:9",
     {"equipment_before": [0, 1]+[0]*35, "equipment_slots": [1, 0]+[0]*35,
      "equipment_proof": "req:equip_head"}),
])
def test_dream_historical_effect_not_ack_only(tmp_path, operation, reason, target, data):
    with memory(tmp_path, "self", seed={}) as db:
        for evidence in ({**data, "before": 2, "ack": 3, "after": 4},
                         {**data, "before": 2, "ack": 3, "after": 3}):
            row = event(SCOPE, skill=operation, reason=reason, target=target, evidence=evidence)
            row["payload"]["request_id"] = "req"
            db._store(row, SCOPE)
        reviews = db.dream_candidates("next", 0)
        assert len(reviews) == 2 and sum(bool(r.facts) for r in reviews) == 1
        actual = next(r.view() for r in reviews if r.facts)
        assert actual["scope_relationship"] == "PAST_SESSION_CURRENT_WORLD_BODY_UNKNOWN"
        assert "item" in actual["target"]


def test_hand_transfer_dream_uses_real_equip_skill_name_and_rechecks_witness(tmp_path):
    transfer = dict(cell=[0,64,1], source=9, hand=36, item="wooden_hoe", count=1,
                    carried="wheat_seeds", carried_count=2)
    target = f"{LEVEL}@1:0:64:1:hand:wooden_hoe:9:36"
    measurement = dict(level=LEVEL, epoch=1, crop="wheat", before=[2,0], after=[2,0],
                       transfer=transfer, readback=dict(transfer), witness="req:before",
                       effect="prepare_farm_hand")
    with memory(tmp_path, "self", seed={}) as db:
        for data in (measurement, dict(measurement, readback=dict(transfer, hand=37)),
                     dict(measurement, witness="other:before")):
            row = event(SCOPE, skill="EQUIP", reason="OBSERVED_FARM_HAND", target=target,
                        evidence=dict(before=2, ack=3, after=4, hand_measurement=data))
            row["payload"].update(operation="PREPARE_HAND", request_id="req")
            db._store(row, SCOPE)
        reviews = db.dream_candidates("later",0)
        assert len(reviews)==2
        # Bounded ordinary DREAM review (two at a time); no need to widen it.
        assert db.review_dream_experiences(reviews, "later", 0)
        remaining = db.dream_candidates("later",0)
        reviewed = (*reviews, *remaining)
        assert len(reviewed)==3 and sum(bool(x.facts) for x in reviewed)==1
        learned = next(x.view() for x in reviewed if x.facts)
        assert learned["operation"] == "PREPARE_HAND"
        assert learned["target"] == {"item": "wooden_hoe", "equipment_role": "hand"}
        assert learned["facts"]["returned"] == "wheat_seeds" and learned["facts"]["hand_slot"] == 36
