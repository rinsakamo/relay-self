"""Optional prerequisite selection is an exact reference, never an action."""

import json
from dataclasses import replace

import pytest

from relay_v02.imagine import IdleLandmark
from relay_v02.llama_think import imagine_payload, question_payload
from relay_v02.plugins import Ref
from relay_v02.prerequisites import ProductionRule, RequirementOption
from relay_v02.think import (
    ImagineInput,
    MaterialEvidence,
    NeedTargetType,
    QuestionInput,
    TargetNeed,
    parse_imagine,
    parse_question,
)

REF = Ref("self", "session", "run", "request")
MISSING = object()


def option(item="wheat", minimum=3, observed=0):
    return RequirementOption(ProductionRule("bread", "CRAFT", "bread", ((item, minimum),)),
                             item, minimum, observed)


def answer(alias=MISSING, **extra):
    result = {"question": "What is needed?", "hypotheses": []}
    if alias is not MISSING:
        result["next_goal_ref"] = alias
    return json.dumps({"result": result, **extra})


def source(refs=(), **kwargs):
    return QuestionInput(REF, "hunger", 1, 2, "{}", next_goal_refs=refs, **kwargs)


def test_exact_bound_option_and_omission():
    wheat, second = option(), option("potato", 2)
    bound = source((("req:1", wheat), ("req:4", second)))
    for alias, expected in [(MISSING, None), (None, None), ("req:1", wheat), ("req:4", second)]:
        result = parse_question(bound, answer(alias))
        assert result is not None and result.next_goal is expected
    payload = question_payload(bound, model="fixture", max_tokens=128)
    schema = payload["response_format"]["schema"]["properties"]["result"]
    assert schema["required"] == ["intent", "question", "hypotheses"]
    assert schema["additionalProperties"] is False
    choices = schema["properties"]["intent"]["anyOf"]
    assert [c["properties"]["kind"]["const"] for c in choices] == ["NEXT_GOAL", "REFLECT"]
    assert choices[0]["properties"]["ref"] == {"enum": ["req:1", "req:4"]}
    assert "never an action" in payload["messages"][0]["content"]


@pytest.mark.parametrize("value", ["req:2", "req:5", "REQ:1", "req:1 ", "wheat", {}, ["req:1"], 1, True])
def test_unoffered_or_injected_value_rejected(value):
    assert parse_question(source((("req:1", option()),)), answer(value)) is None


def test_legacy_and_imagine_remain_compatible_without_reference_authority():
    bound = source()
    assert parse_question(bound, answer()).next_goal is None
    assert parse_question(bound, answer(None)).next_goal is None
    assert parse_question(bound, answer("req:1")) is None
    payload = question_payload(bound, model="fixture", max_tokens=128)
    assert "next_goal_ref" not in payload["response_format"]["schema"]["properties"]["result"]["properties"]
    imagine = ImagineInput(REF, "imagine", 1, 2, "{}", IdleLandmark(("session", 1)), 0, (), ())
    assert parse_imagine(imagine, answer()).next_goal is None
    assert parse_imagine(imagine, answer(None)) is None
    assert parse_imagine(imagine, answer("req:1")) is None
    payload = imagine_payload(imagine, model="fixture", max_tokens=128)
    assert "next_goal_ref" not in payload["response_format"]["schema"]["properties"]["result"]["properties"]


def test_optional_goal_survives_valid_and_invalid_deltas_without_conflating_classification():
    selected = option()
    material = MaterialEvidence("evidence", "wheat", "bread")
    bound = source((("req:1", selected),), knowledge_refs=("record",), material_offer=material)
    valid_delta = {"knowledge_id": "record", "changes": [
        {"op": "ADD", "text": "Observation", "lenses": ["WORLD"], "epistemic_status": "REMEMBERED"}
    ]}
    classification = {"evidence_id": "evidence", "subject": "wheat", "category": "Material"}
    for delta, status in [(valid_delta, "PROPOSED"), ({}, "INVALID"), (None, "NONE")]:
        result = parse_question(bound, answer("req:1", understanding_delta=delta,
                                            classification_delta=classification))
        assert result.next_goal is selected and result.delta_status == status
        assert result.material_proposal is material and result.classification_status == "PROPOSED"
    assert parse_question(bound, answer("req:2", understanding_delta=valid_delta)) is None


@pytest.mark.parametrize("refs", [
    [], (("other:1", option()),), (("req:5", option()),),
    (("req:1", option()), ("req:1", option())), (("req:1", {}),),
    (("req:1", option()),) * 5,
])
def test_bound_reference_validation(refs):
    with pytest.raises(ValueError, match="next goal references"):
        source(refs)


def test_four_reference_bound_and_typed_inventory_need():
    refs = tuple((f"req:{i}", option()) for i in range(1, 5))
    bound = source(refs)
    assert parse_question(bound, answer("req:4")).next_goal is refs[-1][1]
    food = TargetNeed("hunger", NeedTargetType.FOOD)
    assert food.view() == {"goal_id": "hunger", "target_type": "Food"}
    inventory = TargetNeed("acquire", NeedTargetType.INVENTORY, "oak_planks", 64)
    assert inventory.view() == {"goal_id": "acquire", "target_type": "Inventory",
                                "item": "oak_planks", "minimum": 64}
    with pytest.raises(ValueError, match="food need"):
        replace(food, item="bread", minimum=1)


@pytest.mark.parametrize("item, minimum", [(None, 1), ("a:b", 1), ("A", 1), ("", 1),
                                           ("wheat", 0), ("wheat", 36 * 64 + 1), ("wheat", True), ("wheat", None)])
def test_inventory_need_requires_real_bounded_name_and_count(item, minimum):
    with pytest.raises(ValueError, match="inventory need"):
        TargetNeed("acquire", NeedTargetType.INVENTORY, item, minimum)
