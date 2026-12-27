"""Missing food can re-purpose exploration without fabricating an edible target."""

import asyncio
from math import floor, pi
from time import time_ns

import pytest

from relay_v02.area_exploration import AREA_GOAL
from relay_v02.decision import FOOD_NEED, SEARCH_FOOD_MOTIVE
from relay_v02.look import LookView
from relay_v02.perception import Frame, State
from relay_v02.plugins import ObservedReceipt
from relay_v02.storage import create
from relay_v02.survival import HUNGER_GOAL, RECOVERY_GOAL
from test_v02_a2 import until
from test_v02_b1_stop import events, started
from test_v02_c_walk_runtime import Flat, Trace
from test_v02_frontier_goal import FrontierWorld


class FoodWorld(FrontierWorld):
    def __init__(self, *, step=True, look=False, bread=0, hand=1, busy=0, health=20):
        self.bread, self.hand, self.busy, self.health = bread, hand, busy, health
        super().__init__(step=step, hunger=10)
        self.handlers["REST"] = None
        if look:
            self.handlers["LOOK"] = None
            self.look = LookView("minecraft:overworld", 1, pi, (0, 64, 0))

    def publish(self, *, probe=None, look=None):
        self.sequence += 1
        states = (
            State("BodyHealth", self.health), State("BodyHunger", self.hunger),
            State("Inventory", self.bread, "bread"), State("Inventory", 0, "apple"),
            State("HandReady", self.hand), State("NearbyReady", 1), State("Threat", 0),
            State("Stationary", 1), State("PositionX", 0), State("PositionY", 64),
            State("PositionZ", floor(self.z)), State("StepTarget", self.source),
            State("StepOpen", 1 if self.source else None), State("AtStep", 0 if self.source else None),
            State("BodyBusy", self.busy, "EAT"),
        )
        self.frames.put_nowait(Frame(
            *self.identity, self.sequence, time_ns() // 1_000_000, states,
            native_probe=probe, environment_features=self.feature, walk=self.walk,
            look_focus=self.look if look is None else look,
        ))
        return self.sequence

    async def operate(self, operation, target, ref):
        if operation == "LOOK":
            return await Flat.operate(self, operation, target, ref)
        if operation == "MOVE":
            return await super().operate(operation, target, ref)
        self.operations.append((operation, target))
        before = self.publish(probe=f"{ref.request_id}:before")
        if operation == "REST":
            after = self.publish(probe=f"{ref.request_id}:after")
            return ObservedReceipt(
                ref, after, "RESTED_NO_RECOVERY", operation, target, self.native_session,
                before, None, None, "SUCCESS",
            )
        assert (operation, target) == ("EAT", "bread") and self.bread == 1
        self.sequence += 1
        ack = self.sequence
        self.bread, self.hunger = 0, 16
        after = self.publish(probe=f"{ref.request_id}:after")
        return ObservedReceipt(
            ref, after, "OBSERVED_CONSUMPTION", operation, target, self.native_session,
            before, ack, None, "SUCCESS",
        )


def matching(options, skill):
    return [v for v in options.values() if v != "DEFER" and v["skill"]["skill_id"] == skill]


def test_confirmed_food_need_routes_new_waypoint_without_repeating_failed_move(tmp_path):
    async def exercise():
        root = tmp_path / "self"
        create(root, "食べられるものを探す。", [])
        body, model = FoodWorld(), Trace(choose="MOVE")
        stop, worker, session = await started(root, model, body, explore_regions=True)
        try:
            await until(lambda: len(events(session, "RUN_ENDED")) == 1)
            moved, = matching(model.prompts[0], "MOVE")
            assert moved["goal_id"] == HUNGER_GOAL and moved["action_motive"] == SEARCH_FOOD_MOTIVE
            assert events(session, "RUN_ENDED")[0]["reason"] == "DESTINATION_BLOCKED"
            for _ in range(20):
                await session.perception.wait_through(body.update())
            assert len(body.operations) == 1
            cap = session.execution.capability
            assert not any(c.frontier is not None for c in cap.candidates(goal_limit=None))
            assert HUNGER_GOAL in cap.goals
            model.choose = "EAT"
            body.bread = 1  # A new observed inventory, not invented by search or QUERY.
            await session.perception.wait_through(body.publish())
            await until(lambda: any(v["reason"] == "OBSERVED_CONSUMPTION" for v in events(session, "RUN_ENDED")))
            assert body.operations[-1] == ("EAT", "bread") and body.hunger == 16
        finally:
            stop.set()
            await asyncio.wait_for(worker, 3)
    asyncio.run(exercise())


def test_look_can_seek_food_without_walk_does_not_repeat_empty_view(tmp_path):
    class ThinkCapable(Trace):
        def begin_question(self, *args, **kwargs):
            raise AssertionError("this fixture only accepts LOOK then DEFER")

    async def exercise():
        root = tmp_path / "self"
        create(root, "食べ物を探したい。", [])
        body, model = FoodWorld(step=False, look=True), ThinkCapable(choose="LOOK")
        stop, worker, session = await started(root, model, body, explore_regions=True)
        try:
            await until(lambda: len(events(session, "RUN_ENDED")) == 1)
            found, = matching(model.prompts[0], "LOOK")
            assert found["goal_id"] == HUNGER_GOAL and found["action_motive"] == SEARCH_FOOD_MOTIVE
            for _ in range(20):
                await session.perception.wait_through(body.publish())
            assert len(body.operations) == 1
            assert any(matching(page, "QUESTION") for page in model.prompts)
            assert not matching(model.prompts[-1], "LOOK")
        finally:
            stop.set()
            await asyncio.wait_for(worker, 3)
    asyncio.run(exercise())


@pytest.mark.parametrize(("bread", "hand", "busy"), [(None, 1, 0), (0, None, 0), (0, 1, 1)])
def test_unknown_inventory_or_unavailable_hand_does_not_become_shortage(tmp_path, bread, hand, busy):
    async def exercise():
        root = tmp_path / "self"
        create(root, "食べられるものを探す。", [])
        body, model = FoodWorld(bread=bread, hand=hand, busy=busy), Trace()
        stop, worker, session = await started(root, model, body, explore_regions=True)
        try:
            await until(lambda: session.execution.defers > 0)
            rows = matching(model.prompts[0], "MOVE")
            assert rows and all(v["goal_id"] == AREA_GOAL and "action_motive" not in v for v in rows)
            assert not matching(model.prompts[0], "QUESTION")
            assert session.execution.capability.exploration.target_need(FOOD_NEED) is None
        finally:
            stop.set()
            await asyncio.wait_for(worker, 3)
    asyncio.run(exercise())


def test_physical_search_is_not_conditioned_on_a_think_backend(tmp_path):
    class SelectOnly(Trace):
        begin_question = None

    async def exercise():
        root = tmp_path / "self"
        create(root, "食べたい。", [])
        model, body = SelectOnly(), FoodWorld()
        stop, worker, session = await started(root, model, body, explore_regions=True)
        try:
            await until(lambda: session.execution.defers == 1)
            assert not matching(model.prompts[0], "QUESTION")
            opened, = matching(model.prompts[0], "MOVE")
            assert opened["goal_id"] == HUNGER_GOAL and opened["action_motive"] == SEARCH_FOOD_MOTIVE
        finally:
            stop.set()
            await asyncio.wait_for(worker, 3)
    asyncio.run(exercise())


def test_rest_no_recovery_leaves_food_search_and_recovery_intent(tmp_path):
    class InitialRest(Trace):
        async def select(self, prompt, identifiers):
            self.choose = "REST" if not self.prompts else None
            return await super().select(prompt, identifiers)

    async def exercise():
        root = tmp_path / "self"
        create(root, "体力を戻したい。食べ物も探したい。", [])
        model, body = InitialRest(), FoodWorld(health=13)
        stop, worker, session = await started(root, model, body, explore_regions=True)
        try:
            await until(lambda: session.execution.defers == 1)
            assert len(model.prompts) == 2
            assert events(session, "RUN_ENDED")[0]["reason"] == "RESTED_NO_RECOVERY"
            assert matching(model.prompts[1], "MOVE")[0]["action_motive"] == SEARCH_FOOD_MOTIVE
            assert not matching(model.prompts[1], "REST")
            assert set((HUNGER_GOAL, RECOVERY_GOAL)) <= set(session.execution.capability.goals)
            for _ in range(24):
                await session.perception.wait_through(body.publish())
            assert len(model.prompts) == 2 and len(body.operations) == 1
        finally:
            stop.set()
            await asyncio.wait_for(worker, 3)
    asyncio.run(exercise())
