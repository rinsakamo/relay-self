"""Concurrent physical affordances through normal Runtime; no forced actions."""
import asyncio
from time import time_ns

from relay_v02.agro import AgroView
from relay_v02.creation import creation_targets, creation_wanted
from relay_v02.decision import HOME_GOAL
from relay_v02.observations import ObservedBlock, ObservedObjects
from relay_v02.perception import Frame, Perception, State
from relay_v02.plugins import MockWorldBody
from relay_v02.storage import create
from relay_v02.walk import FrontierDirection, WalkDestination, WalkView
from test_v02_a2 import until
from test_v02_b1_stop import started
from test_v02_c_walk_runtime import Trace

LEVEL = "minecraft:overworld"
HOME = WalkDestination(1, 0, 64, 3, "nearby", "home")
TRUNK = WalkDestination(1, 0, 64, -3, "nearby", "trunk")


class MixedWorld(MockWorldBody):
    supports_frontier_move = True

    def __init__(self):
        super().__init__()
        self.handlers = dict.fromkeys(("MOVE", "CRAFT", "PLACE", "HARVEST", "DIG", "ACQUIRE", "EAT"))
        self.rich = True
        self.daylight = 1
        self.hunger = 8
        self.operations = []

    def publish(self):
        self.sequence += 1
        rich = self.rich
        facts = (
            State("BodyHealth",20), State("BodyHunger",self.hunger), State("Daylight",self.daylight),
            State("Stationary",1), State("HandReady",1), State("NearbyReady",1),State("Threat",0),
            State("PositionX",0), State("PositionY",64), State("PositionZ",0),
            State("StepTarget",1), State("StepOpen",1), State("AtStep",0),
            State("Resting",0),State("Sleeping",0), State("Inventory",2,"bread"), State("Inventory",0,"apple"),
            State("CraftReady",int(rich)),
        )
        if rich:
            facts += (State("Inventory",2,"oak_log"),State("Inventory",4,"oak_planks"),
                      State("Inventory",2,"birch_log"), State("Inventory",0,"birch_planks"),
                      State("Inventory",2,"spruce_log"), State("Inventory",0,"spruce_planks"),
                      State("Inventory",0,"wheat_seeds"),
                      *(State("CraftReady",1,item) for item in ("oak_planks","birch_planks","spruce_planks")),
                      State("PlaceCell",0,LEVEL+"@1:1:64:0"), State("PlaceCell",0,LEVEL+"@1:2:64:0"))
        walk = WalkView("forward", origin_xz=(0.,0.), direction_xz=(0.,-1.), destination=HOME,
                        frontiers=(FrontierDirection("forward",(0.,-1.)),), frontiers_checked=True,
                        fixed_destinations=(HOME,TRUNK) if rich else (HOME,))
        objects = ObservedObjects(LEVEL,1,(ObservedBlock(1,64,-3,"stone"),
                                          ObservedBlock(0,64,-3,"oak_log"),
                                          ObservedBlock(1,64,-2,"short_grass")) if rich else (
                                              ObservedBlock(1,64,-3,"stone"),),())
        agro = (AgroView(LEVEL,1,2,3,None,(0,64,1),alternatives=(
            AgroView(LEVEL,1,0,0,None,(1,64,1),crop="carrot"),)) if rich else None)
        gather = (("DIG","dig:"+"1"*32),("DIG","dig:"+"2"*32)) if rich else ()
        kinds = ((gather[0][1],"oak_log"),(gather[1][1],"short_grass")) if rich else ()
        self.frames.put_nowait(Frame(*self.identity,self.sequence,time_ns()//1_000_000,facts,
            observed_objects=objects, environment_features=(), adjacent_direction=(0,-1),
            agro=agro, walk=walk, gather_offers=gather, gather_kinds=kinds,
            nearby_subjects=(),nearby_subjects_complete=True,nearby_subjects_range=16.))
        return self.sequence

    async def operate(self,*args,**kwargs):
        self.operations.append(args)
        raise AssertionError("The simulated L1 explicitly defers; no action should be sent")


def test_affordances_compete_and_night_motivation_is_independent(tmp_path):
    async def scenario():
        root=tmp_path/"self"
        create(root,"必要なことを観測から考えて選びたい。",[],world="minecraft")
        body=MixedWorld()
        model=Trace()  # Explicit DEFER at every normal L1; no fabricated world effects.
        stop,worker,session=await started(root,model,body,explore_regions=True)
        try:
            await until(lambda: session.execution.defers==1)
            cap=session.execution.capability
            offered=tuple(cap.candidates(goal_limit=None))
            for action, count in (("CRAFT",2),("PLACE",2),("HARVEST",2),("DIG",2)):
                rows=[c for c in offered if c.skill.skill_id==action]
                assert len(rows)==count, (action,rows)
            assert {c.skill.target for c in offered if c.skill.skill_id=="CRAFT"}=={"birch_planks","spruce_planks"}
            assert len(creation_targets(session.perception,"CRAFT"))==3  # physical oak recipe remains available
            assert HOME_GOAL not in cap.goals and any(c.skill.target==TRUNK.target for c in offered)
            assert any(row!="DEFER" and row["skill"]["skill_id"]=="EAT" for row in model.prompts[0].values())
            # Simulated external updates from the same Body, not invented results
            # from a selected action. At dusk, other work affordances disappear.
            body.daylight=0
            body.hunger=20
            body.rich=False
            await session.perception.wait_through(body.publish())
            await until(lambda: any(any(row!="DEFER" and row["goal_id"]==HOME_GOAL
                                          for row in prompt.values()) for prompt in model.prompts))
            assert HOME_GOAL in cap.goals
            assert any(c.skill.target==HOME.target for c in cap.candidates(goal_limit=None))
            for _ in range(20):
                await session.perception.wait_through(body.publish())
            assert not body.operations
        finally:
            stop.set()
            await asyncio.wait_for(worker,3)
    asyncio.run(scenario())


def test_observed_fixture_does_not_turn_the_recipe_physically_unavailable():
    p=Perception("self","session")
    facts=(State("BodyHealth",20),State("HandReady",1), State("CraftReady",1),
           State("CraftReady",1,"crafting_table#oak_planks"),State("CraftReady",1,"birch_planks"),
           State("Inventory",4,"oak_planks"),State("Inventory",0,"crafting_table"),
           State("Inventory",2,"birch_log"),State("Inventory",0,"birch_planks"))
    objects=ObservedObjects(LEVEL,1,(ObservedBlock(1,64,0,"crafting_table"),),())
    frame=Frame("self","session",1,0,facts,observed_objects=objects)
    assert p.receive(frame)
    assert set(creation_targets(p,"CRAFT"))=={"crafting_table#oak_planks","birch_planks"}
    assert not creation_wanted(frame,"crafting_table#oak_planks")
    assert creation_wanted(frame,"birch_planks")
