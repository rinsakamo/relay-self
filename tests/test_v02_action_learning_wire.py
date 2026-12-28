"""ACT_OBSERVE only proposes a bound, typed prediction for ordinary L1."""

import json
from dataclasses import replace

import pytest

from relay_v02.action_learning import ActionPrediction, ActionProbe
from relay_v02.budget import QuestionDepth
from relay_v02.imagine import IdleLandmark
from relay_v02.llama_think import imagine_payload, question_payload
from relay_v02.observations import LIMITS, InspectionAnchor, ObservedBlock
from relay_v02.plugins import Ref
from relay_v02.prerequisites import ProductionRule, RequirementOption
from relay_v02.think import (
    ImagineInput,
    MaterialEvidence,
    QuestionInput,
    parse_imagine,
    parse_question,
)

REF = Ref("self", "session", "run", "request")
SCOPE = (REF.self_id, REF.session_id, 1, ("minecraft:overworld", 2))
PICKUP = ActionProbe("ACQUIRE", "1:2", "wheat", 4, SCOPE)
CRAFT = ActionProbe("CRAFT", "bread", "bread", 63, SCOPE)
ANCHOR = InspectionAnchor("step:1", SCOPE[3], 1, ObservedBlock(0, 64, 2, "oak_log"))
REQ = RequirementOption(ProductionRule("bread", "CRAFT", "bread", (("wheat", 3),)), "wheat", 3, 0)
OMITTED = object()


def source(refs=(("act:1", PICKUP),), **kwargs):
    return QuestionInput(REF, "curiosity", 1, 2, "{}", action_refs=refs, **kwargs)


def check(alias="act:1", delta=2, **extra):
    return dict(kind="ACT_OBSERVE", action_ref=alias, expected_delta=delta, **extra)


def hypothesis(index, observation=OMITTED):
    row = dict(claim=f"Unrestricted claim {index}", prediction=f"Unrestricted prediction {index}")
    if observation is not OMITTED:
        row["check"] = observation
    return row


def answer(*checks, next_goal=None, **extra):
    result = dict(question="What might happen?", hypotheses=[hypothesis(i, c) for i, c in enumerate(checks)])
    if next_goal is not None:
        result["next_goal_ref"] = next_goal
    return json.dumps(dict(result=result, **extra))


@pytest.mark.parametrize("alias, probe, delta", [("act:1", PICKUP, -4), ("act:1", PICKUP, 60),
                                                  ("act:3", CRAFT, -63), ("act:3", CRAFT, 1),
                                                  ("act:1", PICKUP, 0)])
def test_selected_alias_binds_exact_probe_and_typed_predicate(alias, probe, delta):
    bound = source((("act:1", PICKUP), ("act:3", CRAFT)), depth=QuestionDepth.MID)
    result = parse_question(bound, answer(OMITTED, check(alias, delta)))
    assert result.action_prediction == ActionPrediction(1, probe, delta)
    assert result.action_prediction.probe is probe
    assert result.check is result.next_goal is result.body_prediction is result.block_prediction is None
    assert result.hypotheses[0].claim == "Unrestricted claim 0"
    typed = result.hypotheses[1]
    assert typed.status == "UNTESTED" and f"Inventory({probe.subject})" in typed.prediction
    assert f"{delta:+d}" in typed.claim and "Unrestricted" not in typed.claim


@pytest.mark.parametrize("probe", [PICKUP, CRAFT])
def test_schema_only_contains_bound_alias_and_range(probe):
    payload = question_payload(source((("act:2", probe),)), model="fixture", max_tokens=256)
    schema = payload["response_format"]["schema"]["properties"]["result"]
    assert schema["required"] == ["intent", "question", "hypotheses"]
    assert schema["properties"]["hypotheses"]["items"]["required"] == ["claim", "prediction"]
    choices = schema["properties"]["intent"]["anyOf"]
    assert [c["properties"]["kind"]["const"] for c in choices] == ["TEST", "REFLECT"]
    assert choices[0]["properties"]["check"]["anyOf"] == [{
        "type": "object", "properties": {"kind": {"const": "ACT_OBSERVE"}, "action_ref": {"const": "act:2"},
          "expected_delta": {"type": "integer", "minimum": -probe.before, "maximum": LIMITS["Inventory"]-probe.before}},
        "required": ["kind", "action_ref", "expected_delta"], "additionalProperties": False,
    }]
    assert "ordinary L1 choice" in payload["messages"][0]["content"]
    assert parse_question(source(), answer(OMITTED)).action_prediction is None
    assert parse_question(source(), answer(None)).action_prediction is None


@pytest.mark.parametrize("observation", [
    check("act:2"), check("act:4"), check("act:1 "), check("ACT:1"), check(["act:1"]), check(True),
    check(delta=True), check(delta=2.0), check(delta=-5), check(delta=LIMITS["Inventory"]-PICKUP.before+1), check(delta=100_000),
    check(delta=None), check(operation="CRAFT"), check(subject="diamond"),
    {"kind": "ACT_OBSERVE", "action_ref": "act:1"},
])
def test_unoffered_injected_or_out_of_range_rejected(observation):
    assert parse_question(source(), answer(observation)) is None


def test_no_mixed_action_inspection_or_requirement_proposal():
    bound = source(depth=QuestionDepth.HIGH, inspection_refs=(("obs:1", ANCHOR),),
                   next_goal_refs=(("req:1", REQ),))
    inspect = dict(kind="INSPECT_NEAR", observation_ref="obs:1", expected_block="oak_log")
    # Both check types can be offered, but one concrete check can be selected.
    assert parse_question(bound, answer(inspect)).check is ANCHOR
    assert parse_question(bound, answer(check())).action_prediction.probe is PICKUP
    assert parse_question(bound, answer(OMITTED, next_goal="req:1")).next_goal is REQ
    assert parse_question(bound, answer(check(), next_goal="req:1")) is None
    assert parse_question(bound, answer(check(), inspect)) is None
    assert parse_question(bound, answer(inspect, check())) is None
    assert parse_question(bound, answer(check(), check())) is None
    # Existing multiple-inspection behavior is deliberately unchanged.
    assert parse_question(bound, answer(inspect, inspect)).check is None
    assert parse_question(bound, answer(check(), None)).action_prediction.probe is PICKUP
    assert parse_question(bound, answer(inspect, dict(inspect, observation_ref="obs:2"))).check is None


def test_no_action_schema_without_offers_and_no_imagine_authority():
    plain = source(())
    imagine = ImagineInput(REF, "imagine", 1, 2, "{}", IdleLandmark(("session", 1)), 0, (), ())
    for payload in (question_payload(plain, model="fixture", max_tokens=256),
                    imagine_payload(imagine, model="fixture", max_tokens=256)):
        assert "ACT_OBSERVE" not in json.dumps(payload)
    assert parse_question(plain, answer(check())) is None
    assert parse_imagine(imagine, answer(check())) is None
    assert parse_imagine(imagine, answer(OMITTED)).action_prediction is None


@pytest.mark.parametrize("refs", [[], (("act:0", PICKUP),), (("act:1", {}),),
                                  (("act:1", PICKUP), ("act:1", CRAFT)), (("act:1", PICKUP),)*4,
                                  (("act:1", replace(PICKUP, scope=("other", *SCOPE[1:]))),)])
def test_bound_reference_validation(refs):
    with pytest.raises(ValueError, match="action references"):
        source(refs)


def test_action_prediction_survives_separate_knowledge_and_classification_paths():
    offer = MaterialEvidence("evidence", "wheat", "bread")
    bound = source(knowledge_refs=("record",), material_offer=offer)
    valid = {"knowledge_id": "record", "changes": [
        {"op": "ADD", "text": "Earlier observation", "lenses": ["WORLD"], "epistemic_status": "REMEMBERED"},
    ]}
    proposal = {"evidence_id": "evidence", "subject": "wheat", "category": "Material"}
    for delta, status in [(valid, "PROPOSED"), ({}, "INVALID"), (None, "NONE")]:
        result = parse_question(bound, answer(check(), understanding_delta=delta, classification_delta=proposal))
        assert result.action_prediction.probe is PICKUP and result.delta_status == status
        assert result.classification_status == "PROPOSED" and result.material_proposal is offer


def test_prediction_uses_total_carried_count_not_single_stack_limit():
    previous = ActionProbe("ACQUIRE", "1:2", "wheat", 65, SCOPE)
    bound = source((("act:1", previous),))
    result = parse_question(bound, answer(check(delta=1)))
    assert result.action_prediction == ActionPrediction(0, previous, 1)
    assert parse_question(bound, answer(check(delta=LIMITS["Inventory"]-previous.before+1))) is None


def explicit_intent(intent, hypotheses=(), **mixed):
    return json.dumps({"result": {"intent": intent, "question": "なぜ？", "hypotheses": list(hypotheses), **mixed}})


def test_single_intent_normalizes_to_existing_typed_prediction_and_next_goal():
    bound = source(depth=QuestionDepth.MID, inspection_refs=(("obs:1", ANCHOR),), next_goal_refs=(("req:1", REQ),))
    test = {"kind": "TEST", "hypothesis_index": 1, "check": check(delta=3)}
    result = parse_question(bound, explicit_intent(test, [hypothesis(0), hypothesis(1)]))
    assert result.action_prediction == ActionPrediction(1, PICKUP, 3)
    assert parse_question(bound, explicit_intent({"kind": "NEXT_GOAL", "ref": "req:1"})).next_goal is REQ
    assert parse_question(bound, explicit_intent({"kind": "REFLECT"})).action_prediction is None
    for invalid in (
        explicit_intent(test, [hypothesis(0)]), explicit_intent(dict(test, extra=True), [hypothesis(0), hypothesis(1)]),
        explicit_intent(dict(test, hypothesis_index=True), [hypothesis(0), hypothesis(1)]),
        explicit_intent(dict(test, check=check("act:3")), [hypothesis(0), hypothesis(1)]),
        explicit_intent(test, [hypothesis(0), hypothesis(1)], next_goal_ref="req:1"),
        explicit_intent({"kind": "REFLECT", "ref": "req:1"}), explicit_intent({"kind": "NEXT_GOAL", "ref": "req:2"}),
        explicit_intent({"kind": "REFLECT"}, [hypothesis(0, check())]),
        explicit_intent({"kind": "REFLECT"}, [hypothesis(0), hypothesis(1), hypothesis(2)]),
    ):
        assert parse_question(bound, invalid) is None
    plain = source(())
    assert parse_question(plain, explicit_intent({"kind": "REFLECT"})) is not None
    assert parse_question(plain, explicit_intent(dict(test, hypothesis_index=0), [hypothesis(0)])) is None
    assert parse_question(plain, explicit_intent({"kind": "NEXT_GOAL", "ref": "req:1"})) is None
