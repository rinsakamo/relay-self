from relay_v02.creation import corroborates_creation, creation_wanted, inventory_recipe
from relay_v02.prerequisites import ProductionRule, production_delta_matches, sufficient_ingredients
from test_v02_long_goal_candidate import setup


def test_exact_shared_recipe_counts_reject_missing_and_extra():
    rule = ProductionRule("table:test", "TABLE_CRAFT", "wooden_pickaxe",
                          (("oak_planks", 3), ("stick", 2)))
    before = {"oak_planks": 4, "stick": 3, "wooden_pickaxe": 1, "dirt": 4}
    after = {"oak_planks": 1, "stick": 1, "wooden_pickaxe": 2, "dirt": 4}
    args = rule.ingredients, rule.product, rule.produced
    assert sufficient_ingredients(rule, before.get)
    assert not sufficient_ingredients(rule, (before | {"stick": None}).get)
    assert production_delta_matches(before, after, *args)
    assert not production_delta_matches(before, after | {"dirt": 5}, *args)
    assert not production_delta_matches(before, after | {"stick": 2}, *args)
    assert corroborates_creation("CRAFT", (2, 4), (1, 8), "oak_planks")


def test_quantity_goal_at_nonzero_stock_and_shared_binding(tmp_path):
    cap, _, feed = setup(tmp_path)
    feed(stock=4)
    assert creation_wanted(cap.perception.body_frame, "oak_planks", minimum=8, discovery=False)
    assert not creation_wanted(cap.perception.body_frame, "oak_planks")
    rules = cap.production_bindings()
    assert ("CRAFT", "oak_planks", "oak_planks", "CraftReady", inventory_recipe("oak_planks")) in rules
    feed(stock=4, hand=0)
    assert not cap.production_bindings()


def test_mixed_body_offer_and_new_quantities_receipt():
    from types import SimpleNamespace

    from adapters.mineflayer.python_protocol import MineflayerInventoryItem
    from adapters.mineflayer.v02_creation import (
        CreateReadback,
        CreationView,
        creation_effect_evidence,
    )

    target = "torch#mix2"
    actor = object()
    def snapshot(coal, stick, torch, dirt, view):
        return SimpleNamespace(actor=actor, hand_ready=True, creation=view,
                               inventory=tuple(MineflayerInventoryItem(n,c,i+9) for i,(n,c) in
                                               enumerate(zip(("coal","stick","torch","dirt"), (coal,stick,torch,dirt),strict=True))))
    origin = SimpleNamespace(snapshot=snapshot(2,3,4,1,CreationView(True,None,None,target,(target,),())),
                             request_id="r:before")
    receipt = CreateReadback("r:before","craft_oak_planks",1,2,None,target,(1,2,8))
    after = SimpleNamespace(snapshot=snapshot(1,2,8,1,CreationView(True,None,receipt,target,(target,),())))
    assert creation_effect_evidence("CRAFT",target,origin,after)
    after.snapshot = snapshot(1,2,8,2,CreationView(True,None,receipt,target,(target,),()))
    assert not creation_effect_evidence("CRAFT",target,origin,after)


def test_mixed_recipe_ordinary_candidate_with_current_body_evidence():
    from relay_v02.creation import creation_targets
    from relay_v02.decision import Capability, Schema
    from relay_v02.perception import Frame, Perception, State

    p=Perception("self","session")
    cap=Capability(p,None)
    cap.operations=frozenset({"CRAFT"})
    cap.exploration=Schema(cap.replace)
    target="torch#mix2"
    facts=(State("CraftReady",1),State("CraftReady",1,target),
           State("Inventory",2,"coal"),State("Inventory",3,"stick"),State("Inventory",0,"torch"))
    assert p.receive(Frame("self","session",1,0,facts,production_rules=(inventory_recipe(target),)))
    assert creation_targets(p,"CRAFT")==(target,)
    assert cap.exploration.observe_creation(p,cap.operations)
    assert any(c.skill.target==target for c in cap.candidates(goal_limit=None))


def test_current_oak_receipt_rejects_unrelated_inventory_delta():
    from types import SimpleNamespace

    from adapters.mineflayer.python_protocol import MineflayerInventoryItem
    from adapters.mineflayer.v02_creation import (
        CreateReadback,
        CreationView,
        creation_effect_evidence,
    )

    actor=object()
    def snapshot(logs,planks,dirt,view):
        return SimpleNamespace(actor=actor,hand_ready=True,creation=view,inventory=tuple(
            MineflayerInventoryItem(name,n,i+9) for i,(name,n) in
            enumerate(zip(("oak_log","oak_planks","dirt"),(logs,planks,dirt),strict=True)) if n))
    origin=SimpleNamespace(snapshot=snapshot(2,4,3,CreationView(True,None,None)),request_id="r:before")
    current=CreateReadback("r:before","craft_oak_planks",1,8,None,quantities=(1,8))
    view=CreationView(True,None,current)
    after=SimpleNamespace(snapshot=snapshot(1,8,3,view))
    assert creation_effect_evidence("CRAFT","oak_planks",origin,after)
    after.snapshot=snapshot(1,8,4,view)
    assert not creation_effect_evidence("CRAFT","oak_planks",origin,after)
