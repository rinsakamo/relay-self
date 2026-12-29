"""Observed HOME intent survives lost local route, without inventing one."""
import asyncio
import json
from math import floor
from time import time_ns

from relay_v02.area_exploration import AREA_GOAL
from relay_v02.decision import HOME_GOAL, HUNGER_GOAL
from relay_v02.home_knowledge import CurrentHome
from relay_v02.observations import ObservedBlock, ObservedObjects
from relay_v02.perception import Frame, State
from relay_v02.storage import create
from test_v02_a2 import until
from test_v02_b1_stop import events, started
from test_v02_c_walk_runtime import Trace
from test_v02_open_frontier_context import KnownCarpet, through

LEVEL = "minecraft:overworld"
HOME = (0, 64, 0)


class HomeWorld(KnownCarpet):
    def __init__(self):
        self.scope = (LEVEL, 1)
        self.home = CurrentHome(*self.scope, HOME)
        self.daylight = 0
        self.threat = 0
        super().__init__()

    def publish(self, *, probe=None, look=None, arrival=None):
        self.sequence += 1
        states = (
            State("BodyHealth", 20), State("BodyHunger", self.hunger),
            State("Inventory", 1, "bread"), State("Inventory", 0, "apple"),
            State("HandReady", 1), State("NearbyReady", 1),
            State("Threat", self.threat), State("Stationary", 1),
            State("PositionX", floor(self.x)), State("PositionY", 64),
            State("PositionZ", floor(self.z)), State("Daylight", self.daylight),
            State("StepTarget", self.source), State("StepOpen", 1 if self.source else None),
            State("AtStep", 0 if self.source else None),
        )
        objects = ObservedObjects(*self.scope, (ObservedBlock(floor(self.x), 63, floor(self.z), "stone"),), ()) if self.scope else None
        self.frames.put_nowait(Frame(
            *self.identity, self.sequence, time_ns() // 1_000_000, states,
            native_probe=probe, environment_features=(), walk=self.walk,
            observed_objects=objects, current_home=self.home, frontier_arrival=arrival,
        ))
        return self.sequence


class ChooseHome(Trace):
    async def select(self, prompt, identifiers):
        options = json.loads(prompt)["options"]
        self.prompts.append(options)
        return next((key for key, row in options.items() if isinstance(row, dict)
                     and row["goal_id"] == HOME_GOAL), identifiers[-1])


def home_choices(cap):
    return tuple(c for c in cap.candidates(goal_limit=None) if c.goal_id == HOME_GOAL)


def test_runtime_retains_home_and_walks_in_stages_only_on_new_grants(tmp_path):
    async def run():
        root = tmp_path / "self"
        create(root, "夜になったら以前休んだ場所へ戻りたい。", [])
        body, backend = HomeWorld(), ChooseHome()
        stop, worker, session = await started(root, backend, body, explore_regions=True)
        try:
            cap = session.execution.capability
            assert HOME_GOAL not in cap.goals  # at home
            body.home = None  # now unloaded, not known destroyed
            await through(session, body.navigate(32, 0))
            assert HOME_GOAL in cap.goals and not home_choices(cap)
            assert not body.operations
            await through(session, body.offer_directions(("left",)))  # +X: away from home
            assert not home_choices(cap)
            assert AREA_GOAL in cap.goals
            await through(session, body.offer_directions(("right",)))  # -X: toward
            await until(lambda: len(events(session, "RUN_ENDED")) == 1)
            assert body.x == 16.5
            assert HOME_GOAL in cap.goals and not home_choices(cap)
            assert len(body.operations) == 1
            await through(session, body.offer_directions(("right",)))
            await until(lambda: len(events(session, "RUN_ENDED")) == 2)
            assert body.x == .5 and HOME_GOAL not in cap.goals
            assert len(body.operations) == 2
            assert all(e["outcome"] == "SUCCESS" and e["reason"] == "DESTINATION_ARRIVED"
                       and e["goal_id"] == HOME_GOAL for e in events(session, "RUN_ENDED"))
            assert all(any(isinstance(row, dict) and row["goal_id"] == HOME_GOAL
                           and row["exploration_move"]["route_ahead"] == "UNKNOWN"
                           for row in prompt.values()) for prompt in backend.prompts if any(
                               isinstance(row, dict) and row["goal_id"] == HOME_GOAL for row in prompt.values()))
        finally:
            stop.set()
            await asyncio.wait_for(worker, 4)
    asyncio.run(run())


def test_unknown_scope_does_not_erase_home_and_same_frame_defer_does_not_repeat(tmp_path):
    async def run():
        root = tmp_path / "self"
        create(root, "夜に休む場所に向かいたい。", [])
        body, backend = HomeWorld(), Trace()
        stop, worker, session = await started(root, backend, body, explore_regions=True)
        try:
            cap = session.execution.capability
            body.home = None
            body.scope = None
            await through(session, body.navigate(32, 0, directions=("right",)))
            assert HOME_GOAL in cap.goals and not home_choices(cap)
            body.scope = (LEVEL, 1)
            await through(session, body.offer_directions(("right", "left")))
            await until(lambda: any(row.get("goal_id") == HOME_GOAL for menu in backend.prompts
                                    for row in menu.values() if isinstance(row, dict)))
            count = len(backend.prompts)
            for _ in range(12):
                await through(session, body.offer_directions(("right", "left")))
            assert len(backend.prompts) == count
            assert HOME_GOAL in cap.goals and not body.operations
            body.hunger = 8
            await through(session, body.offer_directions(("right", "left")))
            await until(lambda: len(backend.prompts) > count)
            assert HUNGER_GOAL in {row["goal_id"] for row in backend.prompts[-1].values() if isinstance(row, dict)}
            body.daylight = 1
            await through(session, body.offer_directions(("right",)))
            assert HOME_GOAL not in cap.goals
            body.daylight = 0
            await through(session, body.offer_directions(("right",)))
            assert HOME_GOAL in cap.goals
            body.scope = ("minecraft:nether", 2)
            await through(session, body.offer_directions(("right",)))
            assert HOME_GOAL not in cap.goals and not home_choices(cap)
        finally:
            stop.set()
            await asyncio.wait_for(worker, 4)
    asyncio.run(run())
