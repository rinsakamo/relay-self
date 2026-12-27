import json
from dataclasses import replace

import pytest

from relay_v02.agro import AgroProof, AgroView, HandTransfer
from relay_v02.long_goal import LongGoalBook, LongGoalCondition, LongGoalProposal
from relay_v02.observations import EnvironmentCell, ObservedBlock, ObservedObjects
from relay_v02.perception import Frame, Perception, State
from relay_v02.prerequisites import CarriedStock

SCOPE = ("session", 0, "minecraft:overworld", 1)
OTHER = ("session", 1, "minecraft:overworld", 2)
CELL = (0,64,1)
def inv(item, amount):
    return LongGoalCondition("inventory", item, amount)
def objective(*steps, purpose="道具を作る", maintain=(), replace_id=None):
    return LongGoalProposal(purpose, steps, maintain, replace_id)
def frame(sequence, values=(), **extra):
    return Frame("self","session",sequence,sequence,(State("BodyHealth",20),*values), **extra)
def observe(book, seq, vals=(), **kwargs):
    f=frame(seq,vals,**kwargs)
    # Exercise actual product observation boundary before passing accepted frame.
    perception=Perception("self","session")
    assert perception.receive(f)
    return book.observe(f,SCOPE)

def test_plan_steps_do_not_advance_on_unknown_or_rewind_consumed_material():
    b=LongGoalBook()
    k=b.accept(objective(inv("oak_log",1), inv("oak_planks",4), inv("crafting_table",1)),SCOPE)
    assert k and not b.active_conditions()
    assert not observe(b,1)
    assert observe(b,2, (State("Inventory",0,"oak_log"),))
    assert b.active_conditions()==(inv("oak_log",1),)
    assert observe(b,3,(State("Inventory",1,"oak_log"),State("Inventory",0,"oak_planks")))
    assert b.active_conditions()==(inv("oak_planks",4),)
    assert observe(b,4,(State("Inventory",0,"oak_log"),State("Inventory",4,"oak_planks"),State("Inventory",0,"crafting_table")))
    assert b.active_conditions()==(inv("crafting_table",1),)
    assert observe(b,5,(State("Inventory",0,"oak_planks"),State("Inventory",1,"crafting_table")))
    assert b.view()[0]["state"]=="COMPLETED" and not b.active_conditions()

def test_carried_stock_zero_and_contradiction_unknown():
    b=LongGoalBook()
    b.accept(objective(inv("wooden_axe",1)), SCOPE)
    assert observe(b,1,carried_stock=CarriedStock(()))
    assert b.active_conditions()
    assert observe(b,2,(State("Inventory",1,"wooden_axe"),),carried_stock=CarriedStock(()))
    assert not b.active_conditions() and b.view()[0]["state"]=="WAITING_OBSERVATION"

def test_scope_replacement_restore_and_cancel():
    b=LongGoalBook()
    k=b.accept(objective(inv("oak_log",1)),SCOPE)
    observe(b,1,(State("Inventory",0,"oak_log"),))
    assert b.active_conditions()
    assert b.observe(frame(2),None) and not b.active_conditions()
    assert observe(b,3,(State("Inventory",0,"oak_log"),))
    assert b.active_conditions()
    c=LongGoalBook.restore(json.loads(json.dumps(b.export())))
    assert c.view()[0]["state"]=="REVIEW_REQUIRED"
    assert not c.observe(frame(4,(State("Inventory",1,"oak_log"),)),OTHER)
    assert c.accept(objective(inv("birch_log",1),replace_id=k),OTHER)==k
    assert c.observe(frame(5,(State("Inventory",0,"birch_log"),)),OTHER)
    assert c.active_conditions()==(inv("birch_log",1),)
    assert c.accept(objective(replace_id=k),OTHER)==k and not c.view()

def test_multiple_goals_dedup_max_and_limits():
    b=LongGoalBook(2)
    a=b.accept(objective(inv("stone",1)),SCOPE)
    assert b.accept(objective(inv("stone",1)),SCOPE)==a
    c=b.accept(objective(inv("stone",1),purpose="別の目的"),SCOPE)
    assert c and c!=a
    assert b.accept(objective(inv("dirt",1)),SCOPE) is None
    observe(b,1,(State("Inventory",0,"stone"),))
    assert b.active_conditions()==(inv("stone",1),)
    assert b.reconsider(a)
    assert b.active_conditions()==(inv("stone",1),)

def test_fixture_and_terrain_require_positive_matching_cell():
    b=LongGoalBook()
    c=LongGoalCondition("fixture","crafting_table",cell=CELL)
    terrain=LongGoalCondition("terrain","air",cell=(1,64,1))
    b.accept(objective(c,terrain),SCOPE)
    obs=ObservedObjects(*SCOPE[2:],(ObservedBlock(1,64,1,"crafting_table"),),())
    assert not observe(b,1,observed_objects=obs)
    f=ObservedObjects(*SCOPE[2:],(ObservedBlock(*CELL,"crafting_table"),),())
    assert observe(b,2,observed_objects=f)
    assert b.view()[0]["index"]==1
    cell=EnvironmentCell(*SCOPE[2:],1,64,1,"air")
    assert observe(b,3,environment_cells=(cell,))
    assert b.view()[0]["state"]=="COMPLETED"

def test_agriculture_distinct_correlated_milestones():
    b=LongGoalBook()
    c=LongGoalCondition("harvested","wheat",cell=CELL)
    b.accept(objective(c,c),SCOPE)
    ag=AgroView(*SCOPE[2:],1,0,None,CELL)
    assert observe(b,1,agro=ag)
    assert b.active_conditions()==(c,)
    proof=AgroProof("run:before","harvest_wheat",CELL)
    done=replace(ag,harvest=None,wheat=1,readback=proof)
    assert observe(b,2,agro=done,native_probe="run:after:0")
    assert b.view()[0]["index"]==1
    observe(b,3,agro=done,native_probe="run:after:0")
    assert b.view()[0]["index"]==1
    good=replace(done,readback=replace(proof,witness="next:before"))
    assert observe(b,4,agro=good,native_probe="next:after:0")
    assert b.view()[0]["state"]=="COMPLETED"

def test_maintenance_hints_never_act_as_machine_conditions():
    b=LongGoalBook()
    b.accept(objective(inv("bread",2),maintain=("食べすぎない","bread",)), SCOPE)
    assert observe(b,1,(State("Inventory",2,"bread"),))
    assert not observe(b,2,(State("Inventory",None,"bread"),))
    assert b.view()[0]["state"]=="COMPLETED"
    assert not observe(b,3,(State("Inventory",0,"bread"),))
    assert b.view()[0]["state"]=="COMPLETED"

@pytest.mark.parametrize("args",[("inventory","bread",True),("inventory","bread",0),("terrain","stone",None),("sown","notcrop",None,CELL),("unknown","bread",1),("fixture","unknown")])
def test_invalid_condition(args):
    with pytest.raises(ValueError):
        LongGoalCondition(*args)

def test_completed_is_terminal_even_after_scope_change_or_reconsider():
    b = LongGoalBook()
    key = b.accept(objective(inv("stone", 1)), SCOPE)
    assert observe(b, 1, (State("Inventory", 1, "stone"),))
    assert not b.reconsider(key)
    assert not b.observe(frame(2), OTHER)
    restored = LongGoalBook.restore(json.loads(json.dumps(b.export())))
    assert restored.view()[0]["state"] == "COMPLETED"
    assert not restored.active_conditions()
    assert restored.accept(objective(inv("bread", 1), replace_id=key), OTHER) == key

@pytest.mark.parametrize("kind,item",[("tilled","wooden_hoe"),("sown","wheat_seeds")])
def test_current_hand_prepare_offer_activates_matching_prerequisite(kind,item):
    b = LongGoalBook()
    wanted = LongGoalCondition(kind,"wheat",cell=CELL)
    b.accept(objective(wanted),SCOPE)
    preparation = HandTransfer(CELL,9,36,item,1,None,0)
    matching = AgroView(*SCOPE[2:],1,0,None,None,prepare=preparation)
    assert observe(b,1,agro=matching)
    assert b.active_conditions()==(wanted,)
    wrong = replace(matching,prepare=replace(preparation,cell=(2,64,2)))
    assert observe(b,2,agro=wrong)
    assert not b.active_conditions()
