"""A knowledge hint may link current evidence/conditions, never authorize one."""
import json
from dataclasses import replace

import pytest

from relay_v02.calibration import question_calibration_inputs
from relay_v02.decision import Capability, Context, Schema
from relay_v02.long_goal import LongGoalCondition
from relay_v02.perception import Perception
from relay_v02.prerequisites import ProductionRule, RequirementOption
from test_v02_action_learning_craft import REF, frame


def test_actual_calibration_links_current_missing_recipe_and_will_test():
    *_, will, guide = question_calibration_inputs()
    data = json.loads(guide.prompt)
    assert len(guide.external_knowledge_refs) == 2
    for row in data["external_knowledge"]:
        link = row["purpose_link"]
        assert link["purpose_ref"] == "purpose_progress"
        assert link["state"] == "PRESENTED_REFERENCE"
        (alias,) = link["related_next_refs"]
        req = dict(guide.next_goal_refs)[alias]
        assert (req.rule.product, req.item, req.minimum, req.observed) == ("bread", "wheat", 3, 0)
        assert data["next_goal_options"][alias]["missing"] == 3
        # The actual matched shortage is not repeated or turned into a TEST.
        assert not row.get("matching_test_refs") and "requirement" not in link
    data = json.loads(will.prompt)
    row = data["external_knowledge"][0]
    link = row["purpose_link"]
    assert will.structured_output and row["matching_test_refs"]
    (alias,) = row["matching_test_refs"]
    probe = dict(will.action_refs)[alias]
    assert probe.operation == "CRAFT" and probe.subject == "oak_planks" and probe.before == 0
    assert alias in link["related_action_refs"]
    subjects = {dict(will.long_goal_options)[ref].subject for ref in link["related_long_refs"]}
    assert {"oak_log", "oak_planks"} <= subjects


@pytest.mark.parametrize("change", ["unoffered", "wrong_recipe", "prose_test", "missing_purpose", "state", "hidden_alias"])
def test_input_rejects_false_or_dangling_links(change):
    *_, request, _ = question_calibration_inputs()
    data = json.loads(request.prompt)
    row = data["external_knowledge"][0]
    if change == "unoffered":
        row["purpose_link"]["related_action_refs"] = ["act:999"]
    elif change == "hidden_alias":
        del data["action_options"][row["matching_test_refs"][0]]
    elif change == "wrong_recipe":
        row["prediction"]["recipe_id"] = "not:the_recipe"
    elif change == "prose_test":
        del row["prediction"]
    elif change == "missing_purpose":
        row["purpose_link"]["purpose_ref"] = "unknown"
    else:
        row["purpose_link"]["state"] = "NO_CURRENT_REFERENCE"
    with pytest.raises(ValueError, match="external knowledge"):
        replace(request, prompt=json.dumps(data))


@pytest.mark.parametrize("stock", [0, None, 1])
@pytest.mark.parametrize("matching", [True, False])
def test_actual_rule_stock_unknown_and_wrong_recipe_stay_different(stock, matching):
    p = Perception(REF.self_id, REF.session_id)
    cap = Capability(p, None)
    cap.operations = frozenset({"CRAFT"})
    cap.exploration = Schema(cap.replace)
    actual = ProductionRule("craft:oak_planks", "CRAFT", "oak_planks", (("oak_log", 1),), 4)
    body = frame(1, int(stock or 0), 0)
    if stock is None:
        body = replace(body, percepts=tuple(row for row in body.percepts
                                           if not (row.type == "Inventory" and row.subject == "oak_log")))
    body = replace(body, production_rules=(actual,))
    assert p.receive(body)
    ctx = Context(None, cap)
    probes = cap.action_probes()
    conditions = (LongGoalCondition("inventory", "oak_planks", 1),)
    options = (RequirementOption(actual, "oak_log", 1, 0),) if stock == 0 else ()
    row = dict(subjects=["oak_log", "oak_planks"], prediction=dict(
        operation="CRAFT", subject="oak_planks", predicate="ACTION_INVENTORY_DELTA",
        before=0, expected_delta=4, recipe_id=actual.rule_id if matching else "different:craft",
    ))
    exact, _, related_next, _, requirement = ctx._knowledge_purpose_basis(
        row, probes, options, conditions, {}, frozenset({"oak_planks"}), None)
    assert bool(exact) == (stock == 1 and matching)
    if not matching:
        assert requirement is None
    else:
        assert requirement["missing"] == ([dict(item="oak_log", minimum=1, observed=0)] if stock == 0 else [])
        assert requirement.get("unknown", []) == (["oak_log"] if stock is None else [])
    assert tuple(related_next) == options
