"""The ordinary Runtime provisions the frontier need and physical option separately."""
import asyncio
from math import floor
from time import time_ns

from relay_v02.area_exploration import AREA_GOAL
from relay_v02.decision import HUNGER_GOAL, STEP_GOAL
from relay_v02.observations import EnvironmentFeature
from relay_v02.perception import Frame, State
from relay_v02.plugins import FrontierMoveReceipt
from relay_v02.storage import create
from relay_v02.walk import WalkView, frontier_target
from test_v02_a2 import until
from test_v02_b1_stop import events, started
from test_v02_c_walk_runtime import Flat, Trace


class FrontierWorld(Flat):
    supports_frontier_move = True

    def __init__(self, *, step=True, z=0.0, hunger=20):
        self.z = z
        self.feature = ()
        super().__init__(walk=self._walk() if step else None, look=False, hunger=hunger)

    def _walk(self):
        return WalkView("forward", origin_xz=(0., self.z), direction_xz=(0., 1.))

    def update(self, *, step=True, z=None):
        if z is not None:
            self.z = z
        self.walk = self._walk() if step else None
        self.source = self.sequence + 1 if step else None
        return self.publish()

    def publish(self, *, probe=None, look=None):
        self.sequence += 1
        states = (
            State("BodyHealth", 20), State("BodyHunger", self.hunger),
            State("Inventory", 1, "bread"), State("Inventory", 0, "apple"),
            State("HandReady", 1), State("NearbyReady", 1), State("Threat", 0),
            State("Stationary", 1), State("PositionX", 0), State("PositionY", 64),
            State("PositionZ", floor(self.z)), State("StepTarget", self.source),
            State("StepOpen", 1 if self.source else None), State("AtStep", 0 if self.source else None),
        )
        self.frames.put_nowait(Frame(*self.identity, self.sequence, time_ns() // 1_000_000,
                                     states, native_probe=probe, environment_features=self.feature,
                                     walk=self.walk))
        return self.sequence

    async def operate(self, operation, target, ref):
        # Test-only independently supplied stop observation. Real Runtime's
        # receipt matching remains on, and LiveBody/Native have separate tests.
        assert (operation, target) == ("MOVE", frontier_target(self.source))
        self.operations.append((operation, target))
        self.z += 3.5
        self.walk = None
        self.source = None
        seq = self.publish(probe=f"{ref.request_id}:part:0:next")
        return FrontierMoveReceipt(ref, seq, "DESTINATION_BLOCKED", target,
                                   self.native_session, outcome="FAILED", segments=1,
                                   forward=3.5, horizontal_distance=3.5, cause="FOOT_CLEARANCE")


def ensure_weak_option(options):
    frontier = [(k, row) for k, row in options.items() if isinstance(row, dict) and "exploration_move" in row]
    key, row = frontier[0]
    assert len(frontier) == 1
    assert row["goal_id"] == AREA_GOAL and row["score"] <= 0.07
    assert row["exploration_move"] == {"direction": "forward", "max_blocks": 16, "route_ahead": "UNKNOWN"}
    return key


def test_no_walk_preserves_motive_without_waking_llm(tmp_path):
    async def test():
        root = tmp_path / "self"
        create(root, "周囲を確かめたい。", [])
        model, body = Trace(), FrontierWorld(step=False)
        stop, worker, session = await started(root, model, body, explore_regions=True)
        try:
            assert session.execution.capability.goals[AREA_GOAL].strength > 0
            assert STEP_GOAL not in session.execution.capability.goals
            for _ in range(16):
                await session.perception.wait_through(body.update(step=False))
            assert session.execution.capability.area_status == ("NO_CURRENT_ACTION", ())
            assert not model.prompts and not body.operations
            await session.perception.wait_through(body.update())
            await until(lambda: len(model.prompts) == 1)
            ensure_weak_option(model.prompts[0])
        finally:
            stop.set()
            await asyncio.wait_for(worker, 3)
    asyncio.run(test())


def test_known_first_step_does_not_block_exploration_or_push_out_hunger(tmp_path):
    async def test():
        root = tmp_path / "self"
        create(root, "食べることと探索の両方を考える。", [])
        model, body = Trace(), FrontierWorld(z=2., hunger=10)
        stop, worker, session = await started(root, model, body, explore_regions=True)
        try:
            await until(lambda: session.execution.defers == 1)
            await session.perception.wait_through(body.update(z=0.))
            await until(lambda: session.execution.defers == 2)
            cap = session.execution.capability
            assert not cap.area.fresh_move(session.perception.body_frame)
            options = model.prompts[-1]
            ensure_weak_option(options)
            assert any(row != "DEFER" and row["goal_id"] == HUNGER_GOAL for row in options.values())
            for _ in range(20):
                await session.perception.wait_through(body.update())
            assert len(model.prompts) == 2
            # DEFER or a regenerated authority token does not consume the motive or the option.
            assert any(candidate.frontier is not None for candidate in cap.candidates())
            assert not body.operations
        finally:
            stop.set()
            await asyncio.wait_for(worker, 3)
    asyncio.run(test())


def test_observed_block_stays_closed_until_new_local_evidence(tmp_path):
    async def test():
        root = tmp_path / "self"
        create(root, "先の地形を調べたい。", [])
        model, body = Trace(choose="MOVE"), FrontierWorld()
        stop, worker, session = await started(root, model, body, explore_regions=True)
        try:
            await until(lambda: len(events(session, "RUN_ENDED")) == 1)
            ended, = events(session, "RUN_ENDED")
            assert ended["reason"] == "DESTINATION_BLOCKED"
            assert ended["native_evidence"]["progress_blocks"] == 3.5
            for _ in range(12):
                await session.perception.wait_through(body.update())
            cap = session.execution.capability
            assert AREA_GOAL in cap.goals and not any(c.frontier for c in cap.candidates())
            assert len(model.prompts) == 1 and len(body.operations) == 1
            model.choose = None  # Observe the new offer, do not cause another attempt.
            body.feature = (EnvironmentFeature("height_change", "front", 2),)
            await session.perception.wait_through(body.update())
            await until(lambda: session.execution.defers == 1)
            ensure_weak_option(model.prompts[-1])
            assert len(body.operations) == 1
        finally:
            stop.set()
            await asyncio.wait_for(worker, 3)
    asyncio.run(test())
