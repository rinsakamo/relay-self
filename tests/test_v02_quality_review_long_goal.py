"""Downstream typed review -> actual Context -> fitted L2 refs -> normal goal."""
import json
from types import SimpleNamespace

import pytest

from relay_v02.decision import (
    FOOD_RESERVE_GOAL,
    REVIEW_MOVE_GOAL,
    Candidate,
    Goal,
    Skill,
)
from relay_v02.failure_review import Strategy
from relay_v02.llama_think import question_payload
from relay_v02.observations import ObservedBlock, ObservedObjects
from relay_v02.perception import Frame, State
from relay_v02.plugins import Ref
from relay_v02.prerequisites import CarriedStock, ProductionRule
from relay_v02.think import parse_question
from test_v02_sc12_selection import fixture


def setup(tmp_path):
    cap, ctx = fixture(tmp_path, playable=False)
    cap.operations = frozenset({"MOVE", "ACQUIRE", "EAT", "TABLE_CRAFT"})
    cap.question_enabled = True
    def empty(*args, **kwargs):
        return ()
    cap.memory = SimpleNamespace(
        classify=lambda item: "Food" if item == "bread" else "Material",
        classified=lambda category: ("bread",) if category == "Food" else (),
        recent_experience=empty, retrieve=empty, retrieve_historical=empty,
        retrieve_questions=empty, action_verification_candidates=empty,
        verification_candidates=empty, classification_offer=lambda *_: None,
    )
    p = cap.perception

    def feed(bread=1, world=1, danger=0):
        seq = p.sequence + 1
        assert p.receive(Frame(
            p.self_id, p.session_id, seq, seq,
            (State("Threat", danger), State("BodyHealth", 20), State("BodyHunger", 20),
             State("HandReady", 1), State("NearbyReady", 1), State("Stationary", 1),
             State("Inventory", bread, "bread"), State("Inventory", 9, "wheat"),
             State("BodyBusy", 0, "EAT")),
            observed_objects=ObservedObjects("overworld", world, (ObservedBlock(0, 64, 1, "stone"),), ()),
            carried_stock=(CarriedStock((
                *((("bread", bread),) if bread else ()), ("wheat", 9),
            )) if bread is not None else None),
            production_rules=(ProductionRule("observed:bread", "TABLE_CRAFT", "bread", (("wheat", 3),)),),
        ))
        cap.observe_food_reserve()
        cap.refresh_target_need()
        cap.refresh_long_goals()

    feed()
    candidate = Candidate(Skill("MOVE", "MOVE", "StepOpen", "observed"), FOOD_RESERVE_GOAL, .1)
    purpose, = cap._move_purposes(candidate)
    route = Strategy(*cap.motive_scope(), candidate.goal_id, "MOVE", ("frontier", 1))
    aggregate = cap._purpose_strategy(route, purpose)
    base_seq = p.sequence
    for n in range(2):
        feed()
        pattern = cap.failure_review.complete_purpose(
            aggregate, p.sequence, f"run:{n}", stage="RESOURCE_RECOGNIZED",
            outcome="SUCCESS", reason="DESTINATION_ARRIVED",
        )
    assert p.sequence == base_seq + 2 and pattern is not None
    cap.replace(Goal(REVIEW_MOVE_GOAL, .14, "手段を見直したい", p.sequence, review=pattern))
    return cap, ctx, feed, pattern


def compile_review(cap, ctx, *, max_chars=8192, minimum=False):
    candidate = cap.curiosity_question(REVIEW_MOVE_GOAL)
    assert candidate is not None
    ref = Ref(cap.perception.self_id, cap.perception.session_id, "review", "request")
    return ctx.compile_question(candidate, ref, max_chars, minimum=minimum)


def alternative(source, subject="bread"):
    ref = next(k for k, c in source.long_goal_options if c.kind == "inventory" and c.subject == subject)
    return parse_question(source, json.dumps({"result": {
        "question": "How might the unmet food need be met another way?",
        "hypotheses": [],
        "long_goal": {"purpose": "Prepare food using known ingredients", "steps": [
            {"ref": ref, "count": 4},
        ], "maintain": []},
    }}))


def test_review_payload_has_original_need_distinct_from_recognition(tmp_path):
    cap, ctx, feed, pattern = setup(tmp_path)
    source = compile_review(cap, ctx)
    data = json.loads(source.prompt)
    assert data["goal"]["review_evidence"]["unproductive_searches"][-1]["stage"] == "RESOURCE_RECOGNIZED"
    assert data["reviewed_goal"]["goal_id"] == FOOD_RESERVE_GOAL
    assert data["reviewed_goal"]["active"] is True
    assert data["reviewed_goal"]["observed_food_count"] == 1
    assert data["reviewed_goal"]["need"]["minimum"] == 4
    assert "bread" in {c.subject for _, c in source.long_goal_options}
    assert any(rule["product"] == "bread" and rule["ingredients"] == {"wheat": 3}
               for rule in data["long_goal_rules"])
    wire = question_payload(source, model="fixture", max_tokens=256)
    assert "not acquisition" in wire["messages"][0]["content"]
    assert "Do not force a plan" in wire["messages"][0]["content"]
    assert cap.offer_long_goal(alternative(source))
    assert cap.long_goals.view()[0]["state"] == "ACTIVE"
    assert any(row["current"]["subject"] == "bread" for row in cap.long_goals.view())
    # Observed stock, not the L2 proposal, completes the condition.
    feed(bread=4)
    assert cap.long_goals.view()[0]["state"] == "COMPLETED"


@pytest.mark.parametrize("change", ["stock", "unknown", "world", "danger"])
def test_old_review_does_not_issue_new_stimulus_when_premises_no_longer_match(tmp_path, change):
    cap, ctx, feed, _ = setup(tmp_path)
    source = compile_review(cap, ctx, minimum=True)
    response = alternative(source)
    assert response is not None
    if change == "stock":
        feed(bread=4)
    elif change == "unknown":
        feed(bread=None)
    elif change == "world":
        feed(world=2)
    else:
        feed(danger=1)
    assert not cap.offer_long_goal(response)
    assert not cap.long_goals.view()


def test_minimum_retry_cannot_invent_or_reuse_unfitted_alias(tmp_path):
    cap, ctx, _, _ = setup(tmp_path)
    source = compile_review(cap, ctx, minimum=True)
    data = json.loads(source.prompt)
    assert data["reviewed_goal"]["active"] is True
    assert set(data["long_goal_options"]) == {k for k, _ in source.long_goal_options}
    assert parse_question(source, json.dumps({"result": {
        "question": "Could another means help?", "hypotheses": [],
        "long_goal": {"purpose": "Unknown means", "steps": [{"ref": "lg:999"}], "maintain": []},
    }})) is None
    # No plan is an independently valid answer.
    plain = parse_question(source, json.dumps({"result": {
        "question": "There is not yet enough evidence", "hypotheses": [],
    }}))
    assert plain is not None and plain.long_goal is None


def material_setup(tmp_path):
    from relay_v02.action_assessment import ResourceRequirement
    from test_v02_long_goal_candidate import setup as base

    cap, ctx, feed = base(tmp_path)
    cap.operations |= {"MOVE"}
    cap.question_enabled = True
    for method in ("recent_experience", "retrieve", "retrieve_historical", "retrieve_questions",
                   "action_verification_candidates", "verification_candidates", "classification_offer"):
        setattr(cap.memory, method, lambda *_args, **_kwargs: ())
    feed(stock=0)
    feed(stock=0)
    seq = cap.perception.sequence
    parent_id, goal_id = "fixture:material-purpose", "fixture:material-need"
    cap.replace(Goal(parent_id, .2, "必要な板材を備えたい", seq))
    cap.replace(Goal(goal_id, .25, "板材を8個まで用意したい", seq,
                     resource_need=ResourceRequirement("oak_planks", 8, 0),
                     resource_parent=parent_id))
    candidate = Candidate(Skill("MOVE", "MOVE", "StepOpen", "scope-fixture"), goal_id, .25)
    purpose, = cap._move_purposes(candidate)
    strategy = cap._purpose_strategy(Strategy(*cap.motive_scope(), goal_id, "MOVE", ("frontier", 1)), purpose)
    assert cap.failure_review.complete_purpose(
        strategy, seq-1, "prior", stage="RESOURCE_RECOGNIZED",
        outcome="SUCCESS", reason="DESTINATION_ARRIVED") is None
    pattern = cap.failure_review.complete_purpose(
        strategy, seq, "next", stage="RESOURCE_RECOGNIZED",
        outcome="SUCCESS", reason="DESTINATION_ARRIVED")
    assert pattern is not None
    cap.replace(Goal(REVIEW_MOVE_GOAL, .14, "手段を見直したい", seq, review=pattern))
    return cap, ctx


def run_material_reply(cap, ctx, raw):
    source = compile_review(cap, ctx)
    answer = parse_question(source, raw)
    if answer is None:
        raise ValueError("Invalid structured L2 response")
    if answer.long_goal is None:
        return None
    selected_question = cap.curiosity_question(REVIEW_MOVE_GOAL)
    assert selected_question is not None and cap.offer_long_goal(answer)
    cap.finish_question(selected_question)
    data, options, _ = ctx.compile(4096)
    return json.loads(data), options


def replay_material_action(cap, selected):
    """Actual Action entry, ordinary candidate, independent simulated receipt."""
    import asyncio
    from dataclasses import replace

    from relay_v02.execution import Action
    from relay_v02.plugins import ObservedReceipt

    p = cap.perception
    skill = selected.skill
    ref = Ref(p.self_id, p.session_id, f"review-choice:{p.sequence}", f"craft:{p.sequence}")
    rules = tuple(rule for rule in p.body_frame.production_rules
                  if rule.operation == skill.operation == "CRAFT" and rule.product == skill.target)
    if len(rules) != 1:
        return {"executed": False, "operation": skill.operation, "reason": "NOT_MODELED"}
    rule = rules[0]  # independent fixture follows the observed recipe, not a canned action list

    class Body:
        native_session = "synthetic-native"
        async def operate(self, operation, target, issued):
            assert (operation, target, issued) == (skill.operation, skill.target, ref)
            before = p.body_frame
            assert p.receive(replace(before, sequence=before.sequence+1,
                                     native_probe=f"{ref.request_id}:before"))
            after = p.body_frame
            counts = {item: cap._current_inventory(item) for item, _ in rule.ingredients}
            assert all(type(counts[item]) is int and counts[item] >= amount
                       for item, amount in rule.ingredients)
            assert type(product_count := cap._current_inventory(rule.product)) is int
            counts.update({item: counts[item] - amount for item, amount in rule.ingredients})
            counts[rule.product] = product_count + rule.produced
            ready = int(all(counts[item] >= amount for item, amount in rule.ingredients))
            states = tuple(
                State("Inventory", counts[row.subject], row.subject)
                if row.type == "Inventory" and row.subject in counts
                else State("CraftReady", ready, row.subject)
                if row.type == "CraftReady" and row.subject in ("self", rule.product)
                else row for row in after.percepts
            )
            stock = dict(after.carried_stock.rows)
            stock.update(counts)
            stock = {name: amount for name, amount in stock.items() if amount}
            seq = after.sequence+2
            assert p.receive(replace(after, sequence=seq, native_probe=f"{ref.request_id}:after:0",
                                     percepts=states, carried_stock=CarriedStock(tuple(stock.items()))))
            return ObservedReceipt(ref, seq, "OBSERVED_CRAFT", operation, target, self.native_session,
                                   after.sequence, after.sequence+1, None, "SUCCESS")

    outcome = asyncio.run(Action(Body(), cap).run(skill, ref))
    cap.refresh_long_goals()
    return {"executed": True, "outcome": outcome.outcome, "reason": outcome.reason,
            "observed_terminal": outcome.terminal_observed,
            "inventory": cap._current_inventory(rule.product),
            "long_goals": cap.long_goals.view()}


def test_material_review_binds_an_existing_ordinary_craft_candidate(tmp_path):
    cap, ctx = material_setup(tmp_path)
    source = compile_review(cap, ctx, minimum=True)
    offered = dict(source.long_goal_options)
    ref = next(key for key, condition in offered.items() if condition.subject == "oak_planks")
    raw = json.dumps({"result": {"question": "How to prepare the stock?", "hypotheses": [],
        "long_goal": {"purpose": "Prepare necessary planks", "steps": [{"ref": ref, "count": 8}],
                      "maintain": []}}})
    packet, options = run_material_reply(cap, ctx, raw)
    choice = next(option for option in options.values() if option is not None
                  and option.skill.operation == "CRAFT" and option.skill.target == "oak_planks")
    assert choice.goal_id.startswith("long_goal:")
    assert packet["options"]
    result = replay_material_action(cap, choice)
    assert result["observed_terminal"] and result["outcome"] == "SUCCESS"
    assert result["inventory"] == 4
    assert result["long_goals"][0]["state"] == "ACTIVE"
    _, alternatives, _ = ctx.compile(4096)
    choice = next(option for option in alternatives.values() if option is not None
                  and option.skill.operation == "CRAFT" and option.skill.target == "oak_planks")
    result = replay_material_action(cap, choice)
    assert result["observed_terminal"] and result["outcome"] == "SUCCESS"
    assert result["inventory"] == 8
    assert result["long_goals"][0]["state"] == "COMPLETED"


if __name__ == "__main__":
    import argparse
    from pathlib import Path
    from tempfile import TemporaryDirectory

    parser = argparse.ArgumentParser()
    parser.add_argument("--reply")
    parser.add_argument("--l1")
    args = parser.parse_args()
    with TemporaryDirectory() as directory:
        cap, ctx = material_setup(Path(directory))
        source = compile_review(cap, ctx)
        result = {"l2": question_payload(source, model="fixture", max_tokens=256)}
        if args.reply:
            replayed = run_material_reply(cap, ctx, Path(args.reply).read_text())
            if replayed is None:
                result["l2_outcome"] = "NO_LONG_GOAL"
            else:
                packet, options = replayed
                result["l1"] = packet
                if args.l1:
                    results = []
                    for label in args.l1.split(","):
                        selected = options[label]
                        action = replay_material_action(cap, selected) if selected else {"reason": "DEFER"}
                        results.append(action)
                        if not action.get("executed"):
                            break
                        compiled = ctx.compile(4096)
                        if compiled is None:
                            break
                        text, options, _ = compiled
                        result["next_l1"] = json.loads(text)
                    result["actions"] = results
                    result["action"] = results[-1]
        print(json.dumps(result, ensure_ascii=False, indent=2))
