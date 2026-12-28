"""Ordinary candidate contract: unbound work motives neither disappear nor crowd out L1."""

import json
from types import SimpleNamespace

import pytest

from relay_v02.agro import AGRO_GOALS, AgroView
from relay_v02.creation import CREATE_GOALS
from relay_v02.decision import GATHER_GOAL, HUNGER_GOAL, Goal
from relay_v02.equipment import EQUIPMENT_GOALS, EquipmentView
from relay_v02.observations import ObservedBlock, ObservedObjects
from relay_v02.perception import Frame, State
from relay_v02.think import NeedTargetType
from test_v02_sc12_selection import fixture


def scope(cap, context, notify=lambda: None):
    p = cap.perception
    p.subscribe_frames(cap.exploration.observe_surroundings)
    context.subscribe(notify)
    counter = p.sequence

    def feed(*facts, **extra):
        nonlocal counter
        counter += 1
        assert p.receive(Frame(p.self_id, p.session_id, counter, counter, facts, **extra))

    return feed


def offered(ctx):
    compiled = ctx.compile(4096)
    if compiled is None:
        return (), ()
    prompt, options, _ = compiled
    return [c.skill.skill_id for c in options.values() if c], [
        g["goal_id"] for g in json.loads(prompt)["goals"]
    ]


def test_craft_keeps_intent_without_hand_confirmation_and_wakes_on_grant(tmp_path):
    cap, ctx = fixture(tmp_path)
    cap.operations |= {"CRAFT", "EAT"}
    wakes = []
    frame = scope(cap, ctx, lambda: wakes.append(cap.perception.sequence))
    cap.memory = SimpleNamespace(classify=lambda _: NeedTargetType.FOOD,
                             classified=lambda category: ("bread", "apple") if category == "Food" else ())
    craft = CREATE_GOALS["CRAFT"][0]
    facts = (State("CraftReady", 1), State("CraftReady", 1, "oak_planks"), State("Inventory", 1, "oak_log"),
             State("Inventory", 0, "oak_planks"))
    frame(State("HandReady", None), *facts)
    goal = cap.goals[craft]
    assert goal.strength == 0.3
    assert "CRAFT" not in offered(ctx)[0]
    assert craft not in offered(ctx)[1]
    # Ignored identical frame: no pulse just for a scoped unbound intent.
    wakes.clear()
    frame(State("HandReady", None), *facts)
    assert not wakes

    frame(State("HandReady", 1), State("BodyHunger", 8), *facts)
    assert wakes and cap.goals[craft] == goal
    assert offered(ctx)[0] == ["EAT", "CRAFT"]
    assert HUNGER_GOAL in offered(ctx)[1]

    frame(State("HandReady", None), *facts)
    assert cap.goals[craft] == goal and "CRAFT" not in offered(ctx)[0]
    frame(State("HandReady", 1), *facts)
    assert "CRAFT" in offered(ctx)[0]
    frame(State("Inventory", 0, "oak_log"), State("Inventory", 4, "oak_planks"))
    assert craft not in cap.goals


def test_place_requires_current_cell_and_retires_known_old_site(tmp_path):
    cap, ctx = fixture(tmp_path)
    cap.operations |= {"PLACE"}
    frame = scope(cap, ctx)
    def x(n):
        return State("PositionX", n), State("PositionY", 64), State("PositionZ", 0)

    planks = State("Inventory", 4, "oak_planks")
    place = CREATE_GOALS["PLACE"][0]
    cell = "overworld@1:1:64:0"
    frame(*x(0), planks, State("PlaceCell", 0, cell))
    assert "PLACE" in offered(ctx)[0]
    frame(*x(0), planks)
    assert place in cap.goals
    assert "PLACE" not in offered(ctx)[0]
    frame(*x(1), planks)
    assert place not in cap.goals
    other = "overworld@1:2:64:0"
    frame(*x(1), planks, State("PlaceCell", 0, other))
    assert next(c.skill.target for c in cap.candidates(goal_limit=None)
                if c.skill.skill_id == "PLACE") == other
    frame(*x(1), planks, State("PlaceCell", 1, other))
    assert place not in cap.goals


@pytest.mark.parametrize("material", ["oak_log", "birch_log"])
def test_work_motives_do_not_imply_native_offer_and_positive_evidence_ends_them(tmp_path, material):
    cap, ctx = fixture(tmp_path)
    cap.operations |= {"USE", "UNUSE", "DIG", "ACQUIRE", "HARVEST", "SOW"}
    frame = scope(cap, ctx)
    helmet = EQUIPMENT_GOALS["USE"][0]
    harvest = AGRO_GOALS["HARVEST"][0]
    sow = AGRO_GOALS["SOW"][0]
    objects = ObservedObjects(
        "overworld", 1, (ObservedBlock(0, 64, 6, material),), (),
    )
    gear = EquipmentView((0, 2) + (0,) * 35)
    farm = AgroView("overworld", 1, 1, 0, (0, 64, 1), (1, 64, 0))
    frame(State("HandReady", None), State("NearbyReady", 1), observed_objects=objects, equipment=gear, agro=farm)
    assert {GATHER_GOAL, helmet, harvest, sow} <= cap.goals.keys()
    assert not {"DIG", "PICKUP", "EQUIP", "UNEQUIP", "SOW", "HARVEST"}.intersection(offered(ctx)[0])
    frame(State("HandReady", 1), State("NearbyReady", 1))
    assert {GATHER_GOAL, helmet, harvest, sow} <= cap.goals.keys()
    assert not {"DIG", "PICKUP", "EQUIP", "UNEQUIP", "SOW", "HARVEST"}.intersection(offered(ctx)[0])
    frame(State("Inventory", 1, material), equipment=EquipmentView((2,) + (0,) * 36),
          agro=AgroView("overworld", 1, 0, 1, None, None))
    assert not {GATHER_GOAL, helmet, harvest, sow}.intersection(cap.goals)


def test_post_filter_top_two_ignore_unbound_and_blocked_without_growing_prompt(tmp_path):
    cap, ctx = fixture(tmp_path)
    cap.operations |= {"CRAFT", "EAT"}
    cap.memory = SimpleNamespace(classify=lambda _: NeedTargetType.FOOD,
                             classified=lambda category: ("bread", "apple") if category == "Food" else ())
    frame = scope(cap, ctx)
    frame(State("HandReady", 1), State("BodyHunger", 8), State("Inventory", 1, "bread"),
          State("CraftReady", 1), State("CraftReady", 1, "oak_planks"), State("Inventory", 1, "oak_log"),
          State("Inventory", 0, "oak_planks"))
    cap.replace(Goal(GATHER_GOAL, 0.9, "Materials not bound", 3))
    ctx.blocked = lambda op: op == "CRAFT"
    assert offered(ctx)[0] == ["EAT", "REST"]
    assert GATHER_GOAL not in offered(ctx)[1]
    assert GATHER_GOAL in cap.goals


def test_observed_crop_does_not_activate_an_unsupported_operation(tmp_path):
    cap, ctx = fixture(tmp_path)
    cap.operations -= {"HARVEST"}
    frame = scope(cap, ctx)
    for stock in (1, 0, 1):
        frame(State("HandReady",None), State("NearbyReady",1),
              agro=AgroView("overworld",1,0,stock,None,(0,64,1)))
        assert AGRO_GOALS["HARVEST"][0] not in cap.goals


def test_mixed_craft_motive_survives_temporary_unavailability_and_unknown(tmp_path):
    from relay_v02.creation import inventory_recipe

    cap, ctx = fixture(tmp_path)
    cap.operations |= {"CRAFT", "EAT"}
    cap.memory = SimpleNamespace(classify=lambda _: NeedTargetType.FOOD,
                                 classified=lambda cat: ("bread", "apple") if cat == "Food" else ())
    wakes = []
    frame = scope(cap, ctx, lambda: wakes.append(cap.perception.sequence))
    craft = CREATE_GOALS["CRAFT"][0]
    target = "torch#mix2"

    def observe(ready, coal=2, stick=3, torch=0):
        frame(State("HandReady", 1), State("BodyHunger", 8),
              State("Inventory", 1, "bread"), State("CraftReady", ready),
              State("CraftReady", ready, target),
              State("Inventory", coal, "coal"), State("Inventory", stick, "stick"),
              State("Inventory", torch, "torch"),
              production_rules=(inventory_recipe(target),))

    observe(1)
    desire = cap.goals[craft]
    assert offered(ctx)[0] == ["EAT", "CRAFT"]
    observe(0)
    assert cap.goals[craft] == desire
    assert "CRAFT" not in offered(ctx)[0]
    assert craft not in offered(ctx)[1]
    wakes.clear()
    observe(0)
    assert not wakes
    observe(0, stick=None)
    assert cap.goals[craft] == desire
    assert "CRAFT" not in offered(ctx)[0]
    observe(1)
    assert cap.goals[craft] == desire
    assert offered(ctx)[0] == ["EAT", "CRAFT"]
    observe(0, coal=0, stick=None)
    assert craft not in cap.goals
    observe(0, coal=None)
    assert craft not in cap.goals  # uncertainty cannot create a new intent
    observe(0)
    assert craft in cap.goals  # known inputs and missing product can still motivate
    assert "CRAFT" not in offered(ctx)[0]
    observe(0, torch=4)
    assert craft not in cap.goals
