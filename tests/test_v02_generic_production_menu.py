from copy import deepcopy
from dataclasses import replace
from types import SimpleNamespace

import pytest

from adapters.mineflayer.v02_menu import decode_menu, menu_binding, menu_evidence, proof_valid
from adapters.mineflayer.v02_production import current_productions
from relay_v02.menu import menu_operation
from test_v02_menu_extended import IDS, craft_table
from test_v02_menu_physical import receipt


def plain(item, count):
    return dict(id=item, count=count, plain=True)


def test_registry_craft_offered_and_exact_delta():
    ids = IDS | {"cobblestone_wall": 300}
    before = craft_table(1, 5, material="cobblestone", count=12)
    after = craft_table(3, 6, material="cobblestone", count=6)
    after["slots"][11] = plain(300, 6)
    recipe = dict(name="cobblestone_wall", inputs=[dict(slot=i, id=ids["cobblestone"], count=1)
                                                for i in range(1, 7)],
                  output_id=300, produced=6, loaded=True)
    target = "craft:1:2:7:5:cobblestone_wall"
    view = dict(offers=[target], lease=before, proof=None, window_open=True,
                stock_ids=ids, recipe_offers=[recipe])
    original = decode_menu(view, extended=True)
    rules = current_productions(SimpleNamespace(menu=original), ())
    assert [(r.product, r.ingredients, r.produced) for r in rules] == [
        ("cobblestone_wall", (("cobblestone", 6),), 6)]
    with pytest.raises(ValueError):
        decode_menu(view | {"recipe_offers": []}, extended=True)
    witness = dict(witness="req:before", effect="menu_craft", target=target,
                   before=before | {"ticket":2}, after=after, closed=None, recipe=recipe)
    final = decode_menu(view | {"lease":after,"offers":[],"recipe_offers":[],"proof":witness}, extended=True)
    actor = SimpleNamespace(entity_id=before["actor"])
    a = SimpleNamespace(snapshot=SimpleNamespace(actor=actor,menu=original), request_id="req:before")
    b = SimpleNamespace(snapshot=SimpleNamespace(actor=actor,menu=final), request_id="req:after:1")
    assert menu_binding(a, "TABLE_CRAFT", target)
    assert menu_evidence("TABLE_CRAFT", target, a, b)
    wrong = deepcopy(after)
    wrong["slots"][11]["count"] = 5
    assert not proof_valid(witness | {"after":wrong}, wrong, ids, generic=True)
    # An otherwise delta-correct replacement is not the selected exact recipe.
    different = recipe | {"inputs":[dict(p, slot=p["slot"]+1) for p in recipe["inputs"]]}
    bad = replace(final, proof=witness | {"recipe":different})
    assert not menu_evidence("TABLE_CRAFT",target,a,
                             SimpleNamespace(snapshot=SimpleNamespace(actor=actor,menu=bad)))


def test_furnace_role_exact_slot_and_scope():
    ids = IDS | {"raw_iron": 300}
    a = receipt(1,5)
    a["shape"] = dict(kind="furnace",type="minecraft:furnace",top=3,size=39)
    a["target"]["kind"] = "furnace"
    a["slots"] = [plain(-1,0) for _ in range(39)]
    a["slots"][3] = plain(300, 4)
    a["furnace_roles"] = [dict(slot=3,input=True,fuel=False)]
    target = "deposit:1:2:7:5:3:300:4:raw_iron:input"
    row = dict(offers=[target],lease=a,proof=None,window_open=True,stock_ids=ids,recipe_offers=[])
    assert menu_operation(target) == "DEPOSIT"
    assert decode_menu(row,extended=True).offers == (target,)
    with pytest.raises(ValueError):
        decode_menu(row | {"offers":[target.replace("input","fuel")]},extended=True)
    b = deepcopy(a)
    b.update(ticket=2,state=6,furnace_roles=[])
    b["slots"][3] = plain(-1,0)
    b["slots"][0] = plain(300,4)
    p = dict(witness="req:before",effect="menu_deposit",target=target,before=a,after=b,closed=None)
    assert proof_valid(p,b,ids,generic=True)
    wrong = deepcopy(b)
    wrong["slots"][0],wrong["slots"][1] = wrong["slots"][1],wrong["slots"][0]
    assert not proof_valid(p | {"after":wrong},wrong,ids,generic=True)
    assert not proof_valid(p | {"after":b|{"generation":3}},b|{"generation":3},ids,generic=True)


@pytest.mark.parametrize("operation,target,kind", [
    ("TABLE_CRAFT", "craft:1:2:7:5:cobblestone_wall", "table"),
    ("DEPOSIT", "deposit:1:2:7:5:3:300:4:raw_iron:input", "furnace"),
    ("DEPOSIT", "deposit:1:2:7:5:4:301:2:coal:fuel", "furnace"),
    ("WITHDRAW", "withdraw:1:2:7:5:2:302:3:iron_ingot", "furnace"),
])
def test_runtime_generic_menu_selection(tmp_path, operation, target, kind):
    import asyncio

    from relay_v02.menu import MENU_REASONS
    from relay_v02.perception import Frame, State
    from relay_v02.plugins import MockWorldBody, ObservedReceipt
    from relay_v02.storage import create
    from test_v02_a2 import until
    from test_v02_b1_stop import events, started
    from test_v02_menu_core import SelectMenu

    class Body(MockWorldBody):
        native_session = "generic-menu-fixture"

        def __init__(self):
            super().__init__()
            self.handlers = {operation: True}
            self.done = False
            self.calls = []

        def publish(self, probe=None, proof=None):
            self.sequence += 1
            states = (State("BodyHealth", 20), State("BodyHunger",20),
                      State("Stationary",1), State("Threat",0),
                      State("NearbyReady",1), State("HandReady",None),
                      State("MenuStock",1,"extended"),
                      State("MenuStock",1,"generic_menu"))
            if kind == "furnace":
                states += (State("MenuStock",1,"furnace_menu"),)
            if not self.done:
                states += (State("MenuOffer",1,target),)
            if proof:
                states += (State("MenuProof",1,proof),)
            self.frames.put_nowait(Frame(*self.identity,self.sequence,self.sequence,states,native_probe=probe))
            return self.sequence

        async def operate(self, action, item, ref):
            assert (action,item) == (operation,target)
            self.calls.append((action,item))
            before = self.publish(f"{ref.request_id}:before")
            ack = self.publish()
            self.done = True
            after = self.publish(f"{ref.request_id}:after:0",f"{ref.request_id}:after|{item}")
            return ObservedReceipt(ref,after,MENU_REASONS[action],action,item,
                                   self.native_session,before,ack,None,"SUCCESS")

    async def run():
        root = tmp_path / "self"
        create(root,"必要な資材を使いたい。",[])
        body = Body()
        stop,worker,session = await started(root,SelectMenu(),body)
        try:
            await until(lambda: any(row["skill_id"] == operation for row in events(session,"RUN_ENDED")))
            assert any(row["skill_id"] == operation and row["outcome"] == "SUCCESS"
                       for row in events(session,"RUN_ENDED"))
            assert body.calls == [(operation,target)]
        finally:
            stop.set()
            await asyncio.wait_for(worker,3)
    asyncio.run(run())


def test_generic_menu_may_omit_unrelated_legacy_items():
    row = receipt(1, 5)
    row["shape"] = dict(kind="furnace", type="minecraft:furnace", top=3, size=39)
    row["target"]["kind"] = "furnace"
    row["slots"] = [plain(-1, 0) for _ in range(39)]
    row["slots"][2] = plain(300, 1)
    row["furnace_roles"] = []
    target = "withdraw:1:2:7:5:2:300:1:iron_ingot"
    offers = dict(offers=[target], lease=row, proof=None, window_open=True,
                  stock_ids={"iron_ingot":300}, recipe_offers=[])
    assert decode_menu(offers, extended=True).offers == (target,)
    with pytest.raises(ValueError):
        decode_menu(offers | {"stock_ids":{"coal":300}}, extended=True)


def test_alternative_recipe_rules_and_aggregate_stock_are_distinct():
    from adapters.mineflayer.v02_production import observed_carried_stock
    from relay_v02.long_goal import LongGoalCondition
    from relay_v02.menu import menu_item, menu_recipe_rule_id
    from relay_v02.perception import State

    ids = IDS | {"torch": 300, "coal": 301, "charcoal": 302, "stick":303}
    before = craft_table(1,5,material="cobblestone",count=1)
    before["slots"][10] = plain(301, 1)
    before["slots"][11] = plain(302, 1)
    before["slots"][12] = plain(303, 1)
    recipes = [dict(name="torch", inputs=[dict(slot=1,id=i,count=1),dict(slot=4,id=303,count=1)],
                    output_id=300, produced=4, loaded=True, variant=f"4-{i}-1-303-1")
               for i in (301,302)]
    targets = ["craft:1:2:7:5:torch~"+r["variant"] for r in recipes]
    row = dict(offers=targets,lease=before,proof=None,window_open=True,stock_ids=ids,recipe_offers=recipes)
    view = decode_menu(row, extended=True)
    rules = current_productions(SimpleNamespace(menu=view), ())
    assert {r.rule_id for r in rules} == {menu_recipe_rule_id(t) for t in targets}
    assert {r.ingredients for r in rules} == {(("coal",1),("stick",1)),(("charcoal",1),("stick",1))}
    assert all(menu_item(t) == "torch" and menu_operation(t) == "TABLE_CRAFT" for t in targets)
    with pytest.raises(ValueError):
        decode_menu(row | {"offers":[targets[0].replace("4-301","4-999")]}, extended=True)
    snapshot=SimpleNamespace(actor=object(),hand_ready=True,inventory=[
        SimpleNamespace(slot=9,name="oak_log",count=64),SimpleNamespace(slot=10,name="oak_log",count=32)])
    stock=observed_carried_stock(snapshot)
    assert stock.count("oak_log")==96
    assert State("Inventory",96,"oak_log").value==96
    assert LongGoalCondition("inventory","oak_log",96).minimum==96
    snapshot.inventory[1].count=65
    assert observed_carried_stock(snapshot) is None
