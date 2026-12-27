import pytest

from relay_v02.action_assessment import (
    ActionAssessment,
    ResourceCost,
    ResourceRequirement,
    RiskFact,
)


@pytest.mark.parametrize(("stock", "status", "feasible"), [
    (0, "MISSING", False), (1, "SATISFIED", True), (None, "UNKNOWN", None),
])
def test_requirement_is_distinct_from_consumption(stock, status, feasible):
    requirement = ResourceRequirement("placement_material", 1, stock)
    assessment = ActionAssessment("reach destination", (requirement,),
                                  (ResourceCost("placement_material", 1),))
    assert requirement.status == status
    assert assessment.feasible is feasible
    assert assessment.costs[0].amount == 1
    assert assessment.missing == ((requirement,) if feasible is False else ())


def test_generic_energy_tool_requirements_and_known_shortage_with_unknown():
    unknown = ResourceRequirement("tool", 1, None)
    enough = ResourceRequirement("energy", 3, 3)
    short = ResourceRequirement("energy", 3, 2)
    assert ActionAssessment("travel", (unknown, enough)).feasible is None
    assessment = ActionAssessment("travel", (unknown, short))
    assert assessment.feasible is False
    assert assessment.missing == (short,)
    assert short.missing == 1
    assert unknown.missing is None


def test_risk_and_cost_remain_choice_context_without_scoring():
    risk = RiskFact("observed_drop", 6, "blocks")
    cost = ResourceCost("health", None)
    assessment = ActionAssessment("escape", costs=(cost,), risks=(risk,))
    assert assessment.feasible is True
    assert not assessment.missing
    assert assessment.view() == {
        "goal_id": "escape",
        "costs": [{"resource": "health", "amount": None}],
        "risks": [{"kind": "observed_drop", "value": 6, "unit": "blocks"}],
    }


@pytest.mark.parametrize("amount", [-1, True, float("inf"), float("nan"), "1"])
def test_invalid_quantities_fail_closed(amount):
    with pytest.raises(ValueError):
        ResourceRequirement("energy", 1, amount)
    with pytest.raises(ValueError):
        ResourceCost("energy", amount)
