
import pytest

from adapters.mineflayer.v02_menu import decode_menu, proof_valid
from relay_v02.menu import MENU_OPERATIONS, current_menu_targets
from relay_v02.minecraft_dev import configured_world
from relay_v02.perception import Frame, Perception, State
from test_v02_menu_physical import receipt
from test_v02_menu_profile import configuration

IDS = {name:i for i,name in enumerate(
    ("dirt","cobblestone","oak_log","oak_planks","stick","wheat","bread","apple","wooden_hoe","wooden_pickaxe"),1
)}


def test_extended_profile_is_explicit():
    world = configured_world(configuration(sorted(MENU_OPERATIONS), "paper_container_v2"), "llama_cpp")
    cfg = world.native(menu=True,menu_extended=True)
    assert cfg.menu and cfg.menu_extended
    assert cfg.argv("bridge.mjs")[-2:] == ("--menu","extended")


def sample(stock, operation, item, count=4, owned=False, required_quantities=None):
    p = Perception("self", "session")
    target = f"{operation.lower()}:1:2:7:5:28:{IDS[item]}:{count}:{item}"
    frame = Frame("self","session",1,1, (
        State("MenuOffer",1,target),State("MenuStock",1,"extended"),
        *((State("MenuOwned",1),) if owned else ()),
        State("Threat",0),State("Stationary",1),State("NearbyReady",1),State("BodyHealth",20),
        *(State("MenuStock",n,k) for k,n in stock.items()),
    ))
    assert p.receive(frame)
    return bool(current_menu_targets(p,operation,food_items={"apple","bread"},material_items={"cobblestone","oak_log"},
                                     required_quantities=required_quantities))


def test_extended_stock_requires_need_and_protects_vital_stock():
    assert not sample({"cobblestone":40},"DEPOSIT","cobblestone")
    assert sample({"cobblestone":35},"DEPOSIT","cobblestone",owned=True)
    assert not sample({"cobblestone":4},"DEPOSIT","cobblestone",owned=True)
    assert not sample({"bread":40},"DEPOSIT","bread")
    assert not sample({"wooden_hoe":40},"DEPOSIT","wooden_hoe")
    assert not sample({"apple":0,"bread":0},"WITHDRAW","bread")
    assert sample({"apple":0,"bread":0},"WITHDRAW","bread",owned=True)
    assert sample({"apple":0,"bread":8},"DEPOSIT","bread",owned=True)
    assert not sample({"apple":0,"bread":7},"DEPOSIT","bread",owned=True)
    assert not sample({"bread":8},"DEPOSIT","bread",owned=True)
    assert not sample({"apple":3,"bread":1},"WITHDRAW","bread",owned=True)
    assert not sample({"bread":0},"WITHDRAW","bread",owned=True)
    assert not sample({"oak_log":1},"WITHDRAW","oak_log")
    assert sample({"oak_log":0},"WITHDRAW","oak_log",owned=True)


def craft_table(ticket,state, *, material, count, output=False):
    empty = dict(id=-1,count=0,plain=True)
    r = receipt(ticket,state)
    r["shape"] = dict(kind="table",type="minecraft:crafting",top=10,size=46)
    r["target"]["kind"] = "table"
    r["slots"] = [empty.copy() for _ in range(46)]
    if count:
        r["slots"][10] = dict(id=IDS[material],count=count,plain=True)
    if output:
        r["slots"][11] = dict(id=IDS["bread"],count=1,plain=True)
    return r


def test_loaded_bread_matches_inventory_and_empty_grid_and_registry():
    before = craft_table(1,5,material="wheat",count=4)
    after = craft_table(2,6,material="wheat",count=1,output=True)
    target = "craft:1:2:7:5:bread"
    recipe = dict(name="bread",inputs=[dict(slot=i,id=IDS["wheat"],count=1) for i in (4,5,6)],
                  output_id=IDS["bread"],produced=1,loaded=True)
    proof = dict(witness="req:before",effect="menu_craft",target=target,before=before,
                 after=after,closed=None,recipe=recipe)
    view = dict(offers=[],lease=after,proof=proof,window_open=True,stock_ids=IDS)
    assert decode_menu(view,extended=True).proof == proof
    with pytest.raises(ValueError):
        decode_menu(view)
    assert not proof_valid(proof,after,None)
    wrong = craft_table(2,6,material="wheat",count=2,output=True)
    assert not proof_valid(proof | {"after":wrong},wrong,IDS)
    assert not proof_valid(proof | {"recipe":recipe | {"output_id":IDS["apple"]}},after,IDS)
    after["slots"][2] = dict(id=IDS["wheat"],count=1,plain=True)
    assert not proof_valid(proof,after,IDS)



def test_loaded_wooden_pickaxe_requires_five_materials_and_same_planks():
    before = craft_table(1,5,material="oak_planks",count=4)
    before["slots"][11] = dict(id=IDS["stick"],count=2,plain=True)
    after = craft_table(2,6,material="oak_planks",count=1)
    after["slots"][11] = dict(id=IDS["wooden_pickaxe"],count=1,plain=True)
    target = "craft:1:2:7:5:wooden_pickaxe"
    recipe = dict(name="wooden_pickaxe",
                  inputs=[dict(slot=i,id=IDS["oak_planks" if i < 4 else "stick"],count=1)
                          for i in (1,2,3,5,8)],
                  output_id=IDS["wooden_pickaxe"],produced=1,loaded=True)
    proof = dict(witness="req:before",effect="menu_craft",target=target,before=before,
                 after=after,closed=None,recipe=recipe)
    view = dict(offers=[],lease=after,proof=proof,window_open=True,stock_ids=IDS)
    assert decode_menu(view,extended=True).proof == proof
    with pytest.raises(ValueError):
        decode_menu(view)
    incomplete = recipe | {"inputs": recipe["inputs"][:-1]}
    assert not proof_valid(proof | {"recipe":incomplete},after,IDS)
    other = [dict(row) for row in recipe["inputs"]]
    other[2]["id"] = 20
    assert not proof_valid(proof | {"recipe":recipe | {"inputs":other}},after,IDS | {"spruce_planks":20})
    assert not sample({"wooden_pickaxe":3},"DEPOSIT","wooden_pickaxe")


def test_storage_respects_current_explicit_quantities_without_changing_ownership():
    need = {"cobblestone": 100}
    assert not sample({"cobblestone": 102}, "DEPOSIT", "cobblestone", owned=True, required_quantities=need)
    assert sample({"cobblestone": 104}, "DEPOSIT", "cobblestone", owned=True, required_quantities=need)
    assert not sample({"cobblestone": 104}, "DEPOSIT", "cobblestone", required_quantities=need)
    assert not sample({"apple": 0, "bread": 12}, "DEPOSIT", "bread", owned=True, required_quantities={"bread":9})
    assert sample({"apple": 0, "bread": 12}, "DEPOSIT", "bread", owned=True, required_quantities={"bread":8})
