"""A HOME repair follows exact-settled placement and current physical offer."""
from dataclasses import replace
from types import SimpleNamespace

from relay_v02.creation import CREATE_GOALS
from relay_v02.decision import HOME_GOAL, Capability, Schema
from relay_v02.home_knowledge import CurrentHome, HomeMaintenance
from relay_v02.observations import ObservedBlock, ObservedObjects
from relay_v02.perception import Frame, Perception, State
from relay_v02.plugins import Ref
from relay_v02.walk import WalkDestination, WalkView

LEVEL = "minecraft:overworld"
SCOPE = (LEVEL, 1)
TARGET = LEVEL + "@1:1:64:0"
OTHER = LEVEL + "@1:-1:64:0"


def current(seq=3, value=1, *, world=LEVEL, home=True, epoch=1, route=True):
    anchor = WalkDestination(seq, 0, 64, 1, "nearby", "home") if home else None
    return Frame("self", "session", seq, 0, (
        State("BodyHealth", 20), State("BodyHunger", 20), State("Threat", 0),
        State("HandReady", 1), State("NearbyReady", 1),
        State("StepTarget", seq if route else None), State("StepOpen", 1 if route else None), State("AtStep", 0 if route else None),
        State("PositionX", 0), State("PositionY", 64), State("PositionZ", 0 if route else 1),
        State("Inventory", 4, "oak_planks"), State("PlaceCell", value, TARGET),
        State("PlaceCell", 0, OTHER),
    ), native_probe="request:after:0" if value else None,
        observed_objects=ObservedObjects(world, epoch, (ObservedBlock(0,64,2,'oak_log'),), ()),
        current_home=CurrentHome(world, epoch, (0,64,1)) if home else None,
        walk=WalkView("forward", origin_xz=(0.,0.), direction_xz=(0.,1.),
                      route_only=True, fixed_destinations=(anchor,) if home and route else ()) if route else None)


def test_proven_home_placement_then_new_air_offer_is_priority_ordinary_place():
    p = Perception("self", "session")
    cap = Capability(p, SimpleNamespace(classified=lambda _: (), classify=lambda _: None))
    cap.operations = frozenset({"PLACE","MOVE"})
    cap.exploration = Schema(cap.replace)
    assert p.receive(current())
    result = SimpleNamespace(outcome="SUCCESS", reason="OBSERVED_PLACEMENT", terminal_observed=True,
                             evidence={"after":3}, ref=Ref("self","session","run","request"))
    skill = SimpleNamespace(operation="PLACE", target=TARGET)
    cap.completed_home_placement(skill, result)
    assert p.receive(current(4, 0, route=False))
    assert cap.exploration.observe_creation(p, cap.operations)
    assert cap.exploration.home_maintenance.targets == (TARGET,)
    rows = [c for c in cap.candidates(goal_limit=None) if c.skill.operation == "PLACE"]
    assert any(c.skill.target == TARGET and c.action_motive == "REPAIR_HOME" for c in rows)
    assert any(c.skill.target == OTHER and c.action_motive != "REPAIR_HOME" for c in rows)
    assert cap.goals[CREATE_GOALS["PLACE"][0]].strength == 0.36
    assert p.receive(current(5,0,home=False,route=False))
    cap.exploration.observe_creation(p, cap.operations)
    assert cap.exploration.home_maintenance.targets == ()
    assert HOME_GOAL not in cap.goals


def test_unconfirmed_placement_unknown_scope_and_other_body_never_prove_repair():
    frame = current()
    home = frame.walk.fixed_destinations[0]
    tracker = HomeMaintenance()
    tracker.completed(frame, 1, home, SCOPE, OTHER)  # accepted offer only, not placed
    assert not tracker.observe(current(4,0), 1, home, SCOPE, (OTHER,))
    tracker.completed(frame, 1, home, SCOPE, TARGET)
    assert tracker.observe(current(4,0), 1, home, SCOPE, (TARGET,))
    for body, scope, current_home in [(1,None,home), (2,SCOPE,home), (2,(LEVEL,2),home), (2,SCOPE,None)]:
        tracker.observe(current(5,0), body, current_home, scope, (TARGET,))
        assert not tracker.targets

    noobs = replace(current(6,0), percepts=tuple(s for s in current(6,0).percepts if s.subject != TARGET))
    tracker.completed(frame, 1, home, SCOPE, TARGET)
    assert not tracker.observe(noobs, 1, home, SCOPE, (TARGET,))


def test_chest_is_exact_ground_placement_with_carried_count_readback():
    from adapters.mineflayer.python_protocol import MineflayerInventoryItem
    from adapters.mineflayer.v02_creation import (
        CreateReadback,
        CreationView,
        PlaceCell,
        creation_binding,
        creation_effect_evidence,
        creation_states,
    )

    cell = PlaceCell(LEVEL, 1, 1, 64, 0, "chest")
    actor = object()
    before_snapshot = SimpleNamespace(actor=actor, hand_ready=True, nearby_ready=True,
        inventory=(MineflayerInventoryItem("chest", 2, 9),),
        creation=CreationView(False, cell, None))
    after_snapshot = SimpleNamespace(actor=actor, hand_ready=True, nearby_ready=True,
        inventory=(MineflayerInventoryItem("chest", 1, 9),),
        creation=CreationView(False, None, CreateReadback("request:before",
            "place_oak_plank", 0, 1, cell)))
    before = SimpleNamespace(snapshot=before_snapshot, request_id="request:before")
    after = SimpleNamespace(snapshot=after_snapshot)
    assert State("Inventory", 2, "chest") in tuple(creation_states(before_snapshot))
    assert creation_binding(before, "PLACE", cell.target) is not None
    assert creation_effect_evidence("PLACE", cell.target, before, after) is not None

def test_repair_cache_retirement_can_only_forget_observed_placement():
    frame = current()
    home = frame.current_home
    tracker = HomeMaintenance()
    cells = [(x, y, z) for x in range(-2,3) for y in range(64,67) for z in range(-1,4)]
    targets = [f"{LEVEL}@1:{x}:{y}:{z}" for x,y,z in cells]
    for seq, target in enumerate(targets[:65], 10):
        tracker.completed(replace(frame, sequence=seq, percepts=(State("PlaceCell",1,target),)),
                          1, home, SCOPE, target)
    assert len(tracker._placements) == 64
    empty = replace(frame, percepts=tuple(State("PlaceCell",0,t) for t in (targets[0],targets[64],targets[65])))
    assert tracker.observe(empty, 1, home, SCOPE, (targets[0],targets[64],targets[65]))
    assert tracker.targets == (targets[64],)
    tracker.observe(empty, 2, home, SCOPE, (targets[64],))
    assert not tracker.targets
