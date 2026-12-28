"""Long-goal stimulus uses only existing exact current physical bindings."""
import json
from types import SimpleNamespace

from relay_v02.long_goal import LongGoalCondition, LongGoalProposal
from relay_v02.observations import ObservedBlock, ObservedObjects
from relay_v02.perception import Frame, State
from relay_v02.prerequisites import CarriedStock, ProductionRule
from test_v02_sc12_selection import fixture


def setup(tmp_path):
    cap, ctx = fixture(tmp_path, playable=False)
    cap.operations = frozenset({"CRAFT", "EAT", "PLACE"})
    cap.memory = SimpleNamespace(classify=lambda item: "Food" if item=="bread" else "Material",
                                 classified=lambda cat: ("bread",) if cat=="Food" else ())
    p=cap.perception
    counter=p.sequence
    def feed(stock=4, hand=1, hunger=20, world=1):
        nonlocal counter
        counter+=1
        assert p.receive(Frame(p.self_id,p.session_id,counter,counter,(
            State("Threat",0),State("BodyHealth",20),State("BodyHunger",hunger),
            State("HandReady",hand),State("NearbyReady",1),State("Stationary",1),
            State("Inventory",2,"oak_log"),State("Inventory",stock,"oak_planks"),
            State("Inventory",1,"bread"),State("Inventory",0,"birch_planks"),
            State("CraftReady",1),State("CraftReady",1,"oak_planks"),
            State("CraftReady",1,"birch_planks"), State("Inventory",2,"birch_log"),
        ),observed_objects=ObservedObjects("overworld",world,(ObservedBlock(0,64,1,"oak_log"),),()),
           carried_stock=CarriedStock((("oak_log",2),*( (("oak_planks",stock),) if stock else ()),("birch_log",2),("bread",1))),
           production_rules=(ProductionRule("craft:oak_planks","CRAFT","oak_planks",(("oak_log",1),),4),)))
        return cap.refresh_long_goals()
    return cap,ctx,feed

def test_long_goal_exact_inventory_uses_ordinary_candidate_above_zero(tmp_path):
    cap,ctx,feed=setup(tmp_path)
    feed()
    exact=LongGoalCondition("inventory","oak_planks",1)
    assert exact in cap.long_goal_options()
    source=SimpleNamespace(long_goal_scope=cap.long_goal_scope(),long_goal_options=(("lg:1",exact),),long_goal_plan_ids=())
    target=LongGoalCondition("inventory","oak_planks",8)
    assert cap.offer_long_goal(SimpleNamespace(source=source,long_goal=LongGoalProposal("木材を確保", (target,))))
    rows=[c for c in cap.candidates(goal_limit=None) if c.goal_id.startswith("long_goal:")]
    assert len(rows)==1 and rows[0].skill.target=="oak_planks"
    assert rows[0].score <= .6
    assert cap.long_goal_provenance(rows[0].goal_id)[0]["index"]==0
    prompt, options,_ = ctx.compile(4096)
    assert json.loads(prompt)["long_goals"][0]["purpose"]=="木材を確保"
    assert any(c and c.skill.target=="oak_planks" for c in options.values())
    # No duplicate notification from repeated identical physical facts.
    assert not feed()
    assert feed(hand=0)
    assert not [c for c in cap.candidates(goal_limit=None) if c.goal_id.startswith("long_goal:")]
    assert feed(hand=1, hunger=8)
    opts=tuple(c for c in ctx.compile(4096)[1].values() if c is not None)
    assert any(c.skill.operation=="EAT" for c in opts)
    # A strong ordinary hunger motive still competes, even with active purpose.
    assert feed(stock=8)
    assert cap.long_goals.view()[0]["state"]=="COMPLETED"
    assert not any(c.goal_id.startswith("long_goal:") for c in cap.candidates(goal_limit=None))

def test_unoffered_and_wrong_world_proposals_are_rejected(tmp_path):
    cap,_,feed=setup(tmp_path)
    feed()
    source=SimpleNamespace(long_goal_scope=cap.long_goal_scope(),long_goal_options=(("lg:1",LongGoalCondition("inventory","oak_planks",1)),),long_goal_plan_ids=())
    rejected=LongGoalProposal("別のアイテム", (LongGoalCondition("inventory","birch_planks",8),))
    assert not cap.offer_long_goal(SimpleNamespace(source=source,long_goal=rejected))
    feed(world=2)
    assert not cap.offer_long_goal(SimpleNamespace(source=source,long_goal=LongGoalProposal("別世界", (LongGoalCondition("inventory","oak_planks",8),))))


def test_long_goal_and_ordinary_creation_use_one_binding_factory(tmp_path, monkeypatch):
    from relay_v02.creation import CREATE_GOALS
    from relay_v02.decision import Goal

    cap, _, feed = setup(tmp_path)
    feed(stock=0)
    goal_id = CREATE_GOALS["CRAFT"][0]
    cap.replace(Goal(goal_id, .30, "ordinary creation", cap.perception.sequence))
    bound = tuple(cap.candidates(goal_limit=None))
    ordinary = next(c for c in bound if c.goal_id == goal_id and c.skill.target == "oak_planks")
    observed = LongGoalCondition("inventory", "oak_planks", 1)
    source = SimpleNamespace(long_goal_scope=cap.long_goal_scope(),
                             long_goal_options=(("lg:1", observed),), long_goal_plan_ids=())
    assert cap.offer_long_goal(SimpleNamespace(
        source=source, long_goal=LongGoalProposal("木材を確保", (LongGoalCondition("inventory", "oak_planks", 8),))))
    combined = [c for c in cap.candidates(goal_limit=None) if c.skill == ordinary.skill]
    assert len(combined) == 1
    assert combined[0].goal_id.startswith("long_goal:")
    assert combined[0].score > ordinary.score

    # Loss of the SAME physical binding removes both motives' offers without
    # consuming either Goal or creating an alternate long-goal action route.
    bindings = cap._work_bindings
    monkeypatch.setattr(cap, "_work_bindings",
                        lambda operation, goal, **kw: (r for r in bindings(operation, goal, **kw)
                                                     if r.skill != ordinary.skill))
    assert not any(c.skill == ordinary.skill for c in cap.candidates(goal_limit=None))
    assert goal_id in cap.goals
    assert cap.long_goals.view()[0]["state"] == "ACTIVE"
