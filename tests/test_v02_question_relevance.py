"""Context prioritises measured purpose variables without creating authority."""
import json
from types import SimpleNamespace

from relay_v02.action_learning import ActionProbe
from relay_v02.decision import Context
from relay_v02.llama_think import question_payload
from test_v02_quality_review_long_goal import compile_review, setup


def test_purpose_review_prioritises_acquisition_over_arrival_and_other_items(tmp_path):
    cap, ctx, _, _ = setup(tmp_path)
    scope = cap.motive_scope()
    unrelated = ActionProbe("ACQUIRE", "other:1", "stone", 1, scope)
    move = ActionProbe("MOVE", "step:1", "route", 0, scope,
                       predicate="ACTION_OBSERVED_OUTCOME", cell=(0, 64, 1),
                       basis="basis", heading=(0, 1))
    acquire = ActionProbe("ACQUIRE", "drop:1", "bread", 1, scope)
    deposit = ActionProbe("DEPOSIT", "deposit:bread:1", "bread", 1, scope)
    cap.action_probes = lambda: (unrelated, move, deposit, acquire)
    source = compile_review(cap, ctx)
    data = json.loads(source.prompt)
    assert source.action_refs[0] == ("act:1", acquire)
    assert data["action_options"]["act:1"]["observed_count"] == 1
    assert data["action_options"]["act:1"]["subject"] == "bread"
    assert set(dict(source.action_refs).values()) <= set(cap.action_probes())
    assert tuple(data["long_goal_options"].values())[0]["subject"] == "bread"
    wire = question_payload(source, model="fixture", max_tokens=256)
    assert "arrival alone is not resource acquisition" in wire["messages"][0]["content"]
    choices = wire["response_format"]["schema"]["properties"]["result"]["properties"]["intent"]["anyOf"]
    assert any(row["properties"]["kind"].get("const") == "REFLECT" for row in choices)


def test_same_cell_and_nearby_are_preferred_over_unrelated_routes():
    candidates = [SimpleNamespace(cell=cell, subject=subject, operation=op) for cell, subject, op in
                  [((9, 64, 0), "route", "MOVE"), ((1, 64, 0), "dirt", "DIG"),
                   ((0, 64, 0), "stone", "DIG")]]
    assert Context._rank_question_probes(candidates, frozenset(), (0, 64, 0)) == tuple(reversed(candidates))
