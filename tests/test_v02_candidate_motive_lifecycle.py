"""One execution binding, qualified motives, and observation-driven menu state."""
from dataclasses import replace
from types import SimpleNamespace

import pytest

from relay_v02.creation import CREATE_GOALS
from relay_v02.decision import HUNGER_GOAL, Candidate, Goal, Skill, aggregate_candidates
from relay_v02.long_goal import LongGoalCondition, LongGoalProposal
from relay_v02.perception import Frame, State
from relay_v02.think import QuestionDepth
from test_v02_long_goal_candidate import setup
from test_v02_menu_reopen import TARGET


@pytest.mark.parametrize("reject_strongest", [False, True])
def test_context_aggregates_after_qualification(tmp_path, monkeypatch, reject_strongest):
    cap, context, feed = setup(tmp_path)
    feed(stock=0, hunger=8)
    ordinary = CREATE_GOALS["CRAFT"][0]
    cap.replace(Goal(ordinary, .30, "ordinary creation", cap.perception.sequence))
    condition = LongGoalCondition("inventory", "oak_planks", 1)
    source = SimpleNamespace(long_goal_scope=cap.long_goal_scope(),
                             long_goal_options=(("lg:1", condition),), long_goal_plan_ids=())
    assert cap.offer_long_goal(SimpleNamespace(source=source, long_goal=LongGoalProposal(
        "木材を確保", (replace(condition, minimum=8),))))
    # Simulate a motive-specific rejection (such as the real REST recovery
    # gate, tested separately), not a physical veto of the same CRAFT.
    if reject_strongest:
        existing = context._excluded_repeat
        monkeypatch.setattr(context, "_excluded_repeat", lambda c, *a: (
            {"reason": "SYNTHETIC_MOTIVE_GATE"} if c.goal_id.startswith("long_goal:")
            else existing(c, *a)))
    _, choices, _ = context.compile(4096)
    kept = [c for c in choices.values() if c]
    combined = [c for c in kept if c.skill.operation == "CRAFT" and c.skill.target == "oak_planks"]
    assert len(combined) == 1
    winner = combined[0]
    if reject_strongest:
        assert winner.goal_id == ordinary and not winner.motive_refs
    else:
        assert winner.goal_id.startswith("long_goal:") and ordinary in winner.motive_refs
    assert any(c.skill.operation == "EAT" for c in kept)
    # No premature motive consumption.
    assert ordinary in cap.goals and cap.long_goals.view()[0]["state"] == "ACTIVE"


def test_distinct_presets_and_questions_survive_and_survival_precedes_plan():
    eat = Skill("EAT", "EAT", "BodyHunger", "bread")
    ordinary = Candidate(eat, HUNGER_GOAL, .30)
    urgent_plan = replace(ordinary, goal_id="long_goal:CONDITION:food", score=.60)
    chosen, = aggregate_candidates((urgent_plan, ordinary))
    assert chosen.goal_id == HUNGER_GOAL and chosen.motive_refs == (urgent_plan.goal_id,)
    skill = Skill("QUESTION", "THINK", "Curiosity", "question")
    questions = [Candidate(skill, "question:1", .4, question_opening=1, question_depth=QuestionDepth.LOW),
                 Candidate(skill, "question:2", .5, question_opening=2, question_depth=QuestionDepth.LOW),
                 Candidate(skill, "question:1", .4, question_opening=1, question_depth=QuestionDepth.MID)]
    assert aggregate_candidates(questions) == tuple(questions)
    other = replace(ordinary, skill=replace(eat, profile="ROUTINE"))
    assert len(aggregate_candidates((ordinary, other))) == 2


def test_menu_observation_updates_without_a_query_and_queries_are_pure(tmp_path):
    cap, _, _ = setup(tmp_path)
    p = cap.perception
    cap.operations = frozenset({"OPEN"})
    # Feed two actual, distinct closed observations without compiling or
    # reading any options in-between. The new observation must retire the old
    # OPEN completion, even if nobody asks for OPEN while it occurs.
    def frame(value, count=1):
        seq = p.sequence + 1
        return Frame(p.self_id, p.session_id, seq, seq, (
            State("BodyHealth", 20), State("BodyHunger", 20), State("Threat", 0),
            State("Stationary", 1), State("HandReady", 1), State("NearbyReady", 1),
            State("PositionX", 0), State("PositionY", 64), State("PositionZ", 0),
            State("MenuOffer", 1, TARGET), State("Inventory", count, "coal"),
            *((State("MenuState", value, TARGET),) if value is not None else ())))
    assert p.receive(frame(12))
    cap.completed_menu(Skill("OPEN", "OPEN", "MenuOffer", TARGET),
                       SimpleNamespace(outcome="SUCCESS", terminal_observed=True))
    assert p.receive(frame(12))
    assert p.receive(frame(None))  # absence/unknown does not reopen the menu
    assert ("OPEN", TARGET) in cap._menu_completed
    assert cap.menu_targets("OPEN") == ()
    assert p.receive(frame(13))
    assert ("OPEN", TARGET) not in cap._menu_completed
    before = (set(cap._menu_completed), dict(cap._menu_open_states), dict(cap._menu_closed_stock))
    for _ in range(20):
        assert cap.menu_targets("OPEN") == (TARGET,)
    assert before == (cap._menu_completed, cap._menu_open_states, cap._menu_closed_stock)


def test_completed_menu_retains_earlier_positive_state_across_other_offer_only():
    from types import SimpleNamespace

    from relay_v02.decision import Capability, Skill
    from relay_v02.perception import Frame, Perception, State

    a = "open:furnace:minecraft:overworld@1:0:64:1"
    b = "open:chest:minecraft:overworld@1:0:64:2"
    for returned in (12, 13, None):
        p = Perception("self", "s")
        cap = Capability(p, None)

        def feed(seq, rows):
            assert p.receive(Frame("self", "s", seq, seq, (
                State("BodyHealth", 20), State("BodyHunger", 20), State("Threat", 0),
                State("Stationary", 1), State("HandReady", 1), State("NearbyReady", 1),
                State("PositionX", 0), State("PositionY", 64), State("PositionZ", 0),
                *(State("MenuOffer", 1, k) for k, v in rows),
                *(State("MenuState", v, k) for k, v in rows if v is not None),
            )))

        feed(1, [(a, 12), (b, 1)])
        cap.completed_menu(Skill("OPEN", "OPEN", "MenuOffer", a),
                           SimpleNamespace(outcome="SUCCESS", terminal_observed=True))
        feed(2, [(b, 1)])
        assert ("OPEN", a) in cap._menu_completed
        feed(3, [(a, returned), (b, 1)])
        assert (("OPEN", a) in cap._menu_completed) is (returned != 13)
        if returned is None:
            feed(4, [(a, 13), (b, 1)])
            assert ("OPEN", a) not in cap._menu_completed

def test_minimum_budget_keeps_internal_alias_without_optional_wire_metadata(tmp_path):
    import json

    cap, context, feed = setup(tmp_path)
    feed(stock=0)
    ordinary = CREATE_GOALS["CRAFT"][0]
    cap.replace(Goal(ordinary, .30, "ordinary creation", cap.perception.sequence))
    condition = LongGoalCondition("inventory", "oak_planks", 1)
    source = SimpleNamespace(long_goal_scope=cap.long_goal_scope(),
                             long_goal_options=(("lg:1", condition),), long_goal_plan_ids=())
    assert cap.offer_long_goal(SimpleNamespace(source=source, long_goal=LongGoalProposal(
        "木材を確保", (replace(condition, minimum=8),))))
    packet, choices, _ = context.compile(4096, minimum=True)
    label, candidate = next((k, c) for k, c in choices.items() if c is not None)
    assert candidate.skill.target == "oak_planks"
    assert ordinary in candidate.motive_refs
    assert "motive_refs" not in json.loads(packet)["options"][label]
