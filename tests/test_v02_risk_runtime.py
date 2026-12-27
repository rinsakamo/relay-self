"""Risk choice: real Runtime/Context and simulated, explicitly observed Body."""

import asyncio
import json
from time import time_ns

import pytest

from relay_v02.decision import move_target
from relay_v02.observations import ObservedBlock, ObservedObjects
from relay_v02.perception import Frame, State
from relay_v02.plugins import DestinationMoveReceipt, MockBackend, MockWorldBody, Receipt
from relay_v02.storage import create
from relay_v02.walk import WalkDestination, WalkView
from test_v02_a2 import until
from test_v02_b1_stop import events, started


class CliffBody(MockWorldBody):
    native_session = "cliff-fixture"
    supports_frontier_move = True

    def __init__(self, *, hp=20, hunger=20, known=True, hold=False):
        super().__init__()
        self.handlers = dict.fromkeys(("MOVE", "EAT"))
        self.hp, self.hunger, self.known, self.hold = hp, hunger, known, hold
        self.pose = (0, 64, 0)
        self.drop_height, self.level = 6, "minecraft:overworld"
        self.commands = []
        self.landing = None
        self.body_available = True

    @property
    def serialized_operations(self):
        return frozenset(self.handlers)

    def publish(self, *, probe=None):
        self.sequence += 1
        seq = self.sequence
        x, y, z = self.pose
        self.landing = WalkDestination(
            seq, x, y-self.drop_height, z+1, "nearby", "descent", drop_height=self.drop_height,
        ) if self.known else None
        walk = WalkView(
            "forward", "nearby", "descent", origin_xz=(float(x), float(z)),
            direction_xz=(0., 1.), destination=self.landing,
            route_only=True, frontiers_checked=True, fixed_destinations=(self.landing,),
        ) if self.landing else None
        states = (
            State("BodyHealth", self.hp), State("BodyHunger", self.hunger),
            State("Inventory", 1, "bread"), State("Inventory", 0, "apple"),
            State("Threat", 0), State("NearbyReady", 1), State("HandReady", 1),
            State("Stationary", 1), State("PositionX", x), State("PositionY", y),
            State("PositionZ", z), State("StepTarget", seq if walk else None),
            State("StepOpen", 1 if walk else None), State("AtStep", 0 if walk else None),
        )
        self.frames.put_nowait(Frame(
            *self.identity, seq, time_ns() // 1_000_000, states,
            native_probe=probe, environment_features=(), walk=walk,
            observed_objects=ObservedObjects(self.level, 1, (ObservedBlock(x, y-1, z, "grass_block"),), ()),
        ))
        return seq

    async def operate(self, operation, target, ref):
        self.commands.append((operation, target))
        assert operation == "MOVE" and self.landing and target == self.landing.target
        if self.hold:
            return Receipt(ref, None, "HOLD")
        dest = self.landing
        self.pose = dest.cell
        self.hp -= 3  # Synthetic server observation, not a Minecraft damage model.
        self.known = False
        terminal = self.publish(probe=f"{ref.request_id}:part:0:next")
        return DestinationMoveReceipt(
            ref, terminal, "DESTINATION_ARRIVED", target, self.native_session,
            outcome="SUCCESS", segments=1,
        )


class IntentProxy(MockBackend):
    """Fixture chooses by perceived state and motive, never by score ranking."""
    def __init__(self, *, choose_risk=True):
        self.prompts = []
        self.choose_risk = choose_risk

    async def select(self, prompt, identifiers):
        data = json.loads(prompt)
        assert tuple(data["options"]) == identifiers
        self.prompts.append(data)
        risk = [(id_, row) for id_, row in data["options"].items()
                if isinstance(row, dict) and "intentional_descent" in row]
        if risk and self.choose_risk and data["current"]["health"] >= 15:
            return risk[0][0]
        return identifiers[-1]


def risks(menu):
    return [row for row in menu.values() if isinstance(row, dict) and "intentional_descent" in row]


@pytest.mark.parametrize("hp, choose_risk, expected", [(20, True, True), (4, True, False), (20, False, False)])
def test_same_known_descent_can_be_chosen_or_declined_without_auto_drop(tmp_path, hp, choose_risk, expected):
    async def scenario():
        root = tmp_path / "self"
        create(root, "私は目的のために必要な時だけ危険を冒す。", [])
        world, backend = CliffBody(hp=hp), IntentProxy(choose_risk=choose_risk)
        stop, worker, session = await started(root, backend, world, explore_regions=True)
        try:
            await until(lambda: bool(backend.prompts))
            menu = backend.prompts[0]["options"]
            offers = risks(menu)
            assert offers
            for row in offers:
                assert row["skill"]["target"] == "place:1:0:58:1"
                marker = row["intentional_descent"]
                assert marker["drop_blocks"] == 6 and marker["damage"] == "UNKNOWN"
                assert tuple(marker["landing"]) == (0, 58, 1)
            if expected:
                await until(lambda: len(events(session, "RUN_ENDED")) >= 1)
                result = events(session, "RUN_ENDED")[0]
                assert world.commands == [("MOVE", "place:1:0:58:1")]
                assert (result["outcome"], result["reason"]) == ("SUCCESS", "DESTINATION_ARRIVED")
                assert world.pose == (0, 58, 1) and world.hp == hp-3
            else:
                await until(lambda: session.execution.defers >= 1)
                assert not world.commands
                assert move_target(session.perception) is None
                assert not any(c.frontier for c in session.execution.capability.candidates(goal_limit=None))
        finally:
            stop.set()
            await asyncio.wait_for(worker, 3)

    asyncio.run(scenario())


def test_unknown_landing_no_move_then_fresh_observation_offers_once(tmp_path):
    async def scenario():
        root = tmp_path / "self"
        create(root, "不明な着地は推測だけで降下しない。", [])
        world, backend = CliffBody(known=False), IntentProxy(choose_risk=False)
        stop, worker, session = await started(root, backend, world, explore_regions=True)
        try:
            cap = session.execution.capability
            assert not any(c.skill.operation == "MOVE" for c in cap.candidates(goal_limit=None))
            for _ in range(10):
                await session.perception.wait_through(world.publish())
            assert not backend.prompts and not world.commands
            world.known = True
            await session.perception.wait_through(world.publish())
            await until(lambda: session.execution.defers == 1)
            assert risks(backend.prompts[0]["options"])
            for _ in range(10):
                await session.perception.wait_through(world.publish())
            assert len(backend.prompts) == 1 and not world.commands
            world.known = False
            await session.perception.wait_through(world.publish())
            assert not any(c.skill.operation == "MOVE" for c in cap.candidates(goal_limit=None))
        finally:
            stop.set()
            await asyncio.wait_for(worker, 3)

    asyncio.run(scenario())


def test_selected_drop_true_hold_does_not_claim_arrival(tmp_path):
    async def scenario():
        root = tmp_path / "self"
        create(root, "停止未確認を成功とみなさない。", [])
        world, backend = CliffBody(hold=True), IntentProxy()
        stop, worker, session = await started(root, backend, world, explore_regions=True)
        try:
            await until(lambda: len(events(session, "RUN_ENDED")) >= 1)
            result = events(session, "RUN_ENDED")[0]
            assert (result["outcome"], result["reason"]) == ("UNKNOWN", "HOLD")
            assert world.pose == (0, 64, 0) and len(world.commands) == 1
            for _ in range(10):
                await session.perception.wait_through(world.publish())
            assert len(world.commands) == 1
        finally:
            stop.set()
            await asyncio.wait_for(worker, 3)

    asyncio.run(scenario())


def test_descent_rebind_same_landing_only_not_different_height_or_world(tmp_path):
    async def scenario():
        root = tmp_path / "self"
        create(root, "同じ着地点のみ再確認する。", [])
        world, backend = CliffBody(), IntentProxy(choose_risk=False)
        stop, worker, session = await started(root, backend, world, explore_regions=True)
        try:
            await until(lambda: session.execution.defers == 1)
            execution = session.execution
            original = next(c for c in execution.capability.candidates(goal_limit=None) if c.descent)
            await session.perception.wait_through(world.publish())
            refreshed = execution.current_move(original)
            assert refreshed is not None and refreshed.skill.target != original.skill.target
            assert refreshed.descent.cell == original.descent.cell
            world.drop_height = 7
            await session.perception.wait_through(world.publish())
            assert execution.current_move(original) is None
            world.drop_height = 6
            world.level = "minecraft:the_nether"
            await session.perception.wait_through(world.publish())
            assert execution.current_move(original) is None
            assert not world.commands
        finally:
            stop.set()
            await asyncio.wait_for(worker, 3)

    asyncio.run(scenario())

def test_disabled_exploration_never_implicitly_selects_deep_drop(tmp_path):
    async def scenario():
        root = tmp_path / "self"
        create(root, "探索を自動で始めない。", [])
        world, backend = CliffBody(), IntentProxy()
        stop, worker, session = await started(root, backend, world, explore_regions=False)
        try:
            for _ in range(12):
                await session.perception.wait_through(world.publish())
            assert not world.commands
            assert move_target(session.perception) is None
            assert all(c.descent is not None for c in session.execution.capability.candidates(goal_limit=None)
                       if c.skill.operation == "MOVE")
        finally:
            stop.set()
            await asyncio.wait_for(worker, 3)
    asyncio.run(scenario())
