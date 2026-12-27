"""Resource assessment on the real Capability and Context entry points."""
import json
from types import SimpleNamespace

import pytest

from relay_v02.decision import Candidate, Goal, Skill
from relay_v02.long_goal import LongGoalCondition, LongGoalProposal
from relay_v02.observations import ObservedBlock, ObservedObjects
from relay_v02.perception import Frame, State
from relay_v02.prerequisites import ProductionRule
from relay_v02.route_construction import RouteObstruction, TerrainChoice
from test_v02_sc12_selection import fixture

SCOPE = ("minecraft:overworld", 1)
CELL = (0, 65, 1)
TARGET = "minecraft:overworld@1:0:65:1#oak_planks"
RULES = (
    ProductionRule("a", "CRAFT", "oak_planks", (("oak_log", 2), ("birch_log", 1)), 4),
    ProductionRule("b", "CRAFT", "oak_planks", (("oak_log", 1), ("spruce_log", 1)), 4),
)


def setup(tmp_path):
    cap, ctx = fixture(tmp_path, playable=False)
    cap.operations = frozenset({"MOVE", "DIG", "ACQUIRE", "CRAFT", "PLACE", "EAT"})
    cap.memory = SimpleNamespace(classify=lambda item: "Food" if item == "bread" else "Material",
                                 classified=lambda cat: ("bread",) if cat == "Food" else ())
    p = cap.perception

    def feed(stock=1, log=2, table=1, hunger=20, recipes=RULES, terrain=False):
        seq = p.sequence + 1
        route = RouteObstruction(SCOPE, (0, 64, 0), seq) if terrain else None
        choices = (TerrainChoice("PLACE", TARGET, CELL, "oak_planks", route),) if route else ()
        frame = Frame(p.self_id, p.session_id, seq, seq, (
            State("BodyHealth", 20), State("BodyHunger", hunger),
            State("Threat", 0), State("HandReady", 1), State("NearbyReady", 1),
            State("Stationary", 1), State("PositionX", 0), State("PositionY", 64),
            State("PositionZ", 0), State("Inventory", stock, "oak_planks"),
            State("Inventory", log, "oak_log"), State("Inventory", 2, "birch_log"),
            State("Inventory", 1, "spruce_log"), State("Inventory", table, "crafting_table"),
            State("Inventory", 1, "bread"), State("PlaceCell", 0, TARGET),
            State("PlaceCell", 0, "minecraft:overworld@1:1:65:0#crafting_table"),
            State("CraftReady", 1), State("CraftReady", 1, "oak_planks"),
        ), observed_objects=ObservedObjects(*SCOPE, (ObservedBlock(0, 64, 2, "oak_log"),), ()),
            route_obstruction=route, terrain_choices=choices, production_rules=recipes,
            gather_offers=(("DIG", "dig:" + "1" * 32),),
            gather_kinds=(("dig:" + "1" * 32, "oak_log"),))
        assert p.receive(frame)
        return cap.refresh_long_goals()

    return cap, ctx, feed


def accept(cap, condition):
    allowed = next((c for c in cap.long_goal_options()
                    if c.kind == condition.kind and c.subject == condition.subject
                    and c.cell == condition.cell), None)
    assert allowed is not None
    source = SimpleNamespace(long_goal_scope=cap.long_goal_scope(),
                             long_goal_options=(("lg:1", allowed),), long_goal_plan_ids=())
    assert cap.offer_long_goal(SimpleNamespace(source=source,
                                               long_goal=LongGoalProposal("test purpose", (condition,))))


def needs(cap):
    return tuple(g.resource_need for g in cap.goals.values() if g.resource_need is not None)


def test_all_recipe_common_requirement_and_fresh_stock_resolution(tmp_path):
    cap, ctx, feed = setup(tmp_path)
    feed()
    accept(cap, LongGoalCondition("inventory", "oak_planks", 8))
    assert not needs(cap)
    assert feed(log=0)
    assert [(v.resource, v.minimum, v.observed) for v in needs(cap)] == [("oak_log", 1, 0)]
    rows = [c for c in cap.candidates(goal_limit=None) if c.goal_id.startswith("acquisition:REQUIRE_RESOURCE:")]
    assert [c.skill.operation for c in rows] == ["DIG"]
    assert not feed(log=0)
    prompt, options, _ = ctx.compile(4096)
    assert json.loads(prompt)["options"]
    assert any(c and c.skill.operation == "DIG" for c in options.values())
    assert feed(log=None)
    assert not needs(cap)  # Unread stock is not a definite shortage.
    assert feed(log=0)
    assert needs(cap)
    assert feed(log=1)
    assert not needs(cap)


@pytest.mark.parametrize(("kind", "item"), [("fixture", "crafting_table"), ("terrain", "oak_planks")])
def test_explicit_goal_material_missing_unknown_and_fulfilled(tmp_path, kind, item):
    cap, _, feed = setup(tmp_path)
    feed(terrain=True)
    condition = LongGoalCondition(kind, item, cell=CELL if kind == "terrain" else None)
    accept(cap, condition)
    kw = "stock" if kind == "terrain" else "table"
    assert not needs(cap)
    feed(terrain=True, **{kw: 0})
    assert [(r.resource, r.minimum, r.observed) for r in needs(cap)] == [(item, 1, 0)]
    feed(terrain=True, **{kw: None})
    assert not needs(cap)
    feed(terrain=True, **{kw: 1})
    assert not needs(cap)


def test_assessment_cost_does_not_veto_available_place(tmp_path):
    cap, ctx, feed = setup(tmp_path)
    feed(stock=1)
    parent_id = "creation:CREATE:placement"
    cap.replace(Goal(parent_id, .8, "place", cap.perception.sequence))
    candidates = [c for c in cap.candidates(goal_limit=None) if c.skill.operation == "PLACE" and c.skill.target == TARGET]
    assert candidates
    assessed = candidates[0].assessment
    assert assessed.feasible is True
    assert assessed.costs[0].amount == 1  # Last item is still a feasible action.
    view = candidates[0].view()
    assert view["resource_requirements"][0]["observed"] == 1
    assert view["costs"] == [{"resource": "oak_planks", "amount": 1}]
    packet, opts, _ = ctx.compile(4096)
    key = next(k for k, c in opts.items() if c and c.skill.operation == "PLACE" and c.skill.target == TARGET)
    assert json.loads(packet)["options"][key]["costs"][0]["amount"] == 1
    feed(stock=0)
    assert not [c for c in cap.candidates(goal_limit=None) if c.skill.operation == "PLACE" and c.skill.target == TARGET]


def test_attack_risk_is_observation_not_an_execution_veto(tmp_path):
    cap, _, feed = setup(tmp_path)
    feed()
    attack = Candidate(Skill("ATTACK", "ATTACK", "Mob", "observed"), "purpose", .5)
    assessment = cap.assess_candidate(attack)
    assert assessment.feasible is True
    assert assessment.risks[0].value == 20


def test_eat_last_known_food_has_explicit_cost_and_remains_a_choice(tmp_path):
    cap, ctx, feed = setup(tmp_path)
    feed(hunger=5)
    rows = [c for c in cap.candidates(goal_limit=None)
            if c.skill.operation == "EAT" and c.skill.target == "bread"]
    assert rows and rows[0].assessment.feasible is True
    assert rows[0].assessment.requirements[0].observed == 1
    assert rows[0].assessment.costs[0].amount == 1
    packet, opts, _ = ctx.compile(4096)
    key = next(k for k, c in opts.items() if c and c.skill.operation == "EAT")
    assert json.loads(packet)["options"][key]["costs"][0] == {"resource": "bread", "amount": 1}
