"""Observation-gated idle exploration through the real CPU Runtime."""
import asyncio
from dataclasses import replace

import pytest

from relay_v02.area_exploration import AREA_GOAL, IDLE_VIEW
from relay_v02.perception import State
from relay_v02.storage import create
from relay_v02.walk import WalkView
from test_v02_a2 import until
from test_v02_b1_stop import events, started
from test_v02_c_explore_runtime import RegionTrace, RegionWorld, quiet_one
from test_v02_c_walk_runtime import by_skill


class FakeClock:
    def __init__(self):
        self.now = 100.0

    def __call__(self):
        return self.now

    def advance(self, seconds):
        self.now += seconds


class IdleWorld(RegionWorld):
    def __init__(self, *, candidate="both", threat=0):
        super().__init__(20, 0)
        self.threat = threat
        self.walk = (
            WalkView("forward", origin_xz=(0., 0.), direction_xz=(0., -1.))
            if candidate in ("both", "move") else None
        )
        self.source = 1 if self.walk is not None else None
        if candidate not in ("both", "look"):
            self.look = None

    async def observe(self):
        frame = await super().observe()
        return replace(frame, percepts=tuple(
            State("Threat", self.threat) if row.type == "Threat" else row
            for row in frame.percepts
        ))


async def open_idle(tmp_path, *, choose=None, candidate="both", threat=0, enabled=True):
    root = tmp_path / "self"
    create(root, "安全な次の視点を探す。", [])
    world, backend, clock = IdleWorld(candidate=candidate, threat=threat), RegionTrace(choose=choose), FakeClock()
    cfg = dict(idle_explore_seconds=10, idle_clock=clock) if enabled else {}
    stop, worker, session = await started(root, backend, world, **cfg)
    await quiet_one(session, world)
    return stop, worker, session, world, backend, clock


@pytest.mark.parametrize("chosen", [None, "LOOK", "MOVE"])
def test_idle_waits_for_both_elapsed_time_and_accepted_frame_once(tmp_path, chosen):
    async def scenario():
        stop, worker, s, world, backend, clock = await open_idle(tmp_path, choose=chosen)
        try:
            clock.advance(9)
            await quiet_one(s, world)
            assert not backend.prompts
            clock.advance(1)
            for _ in range(8):
                await asyncio.sleep(0)
            assert not backend.prompts  # Reaching the time threshold alone is not a trigger.
            await quiet_one(s, world)
            await until(lambda: (
                s.execution.defers == 1 if chosen is None else bool(events(s, "RUN_ENDED"))
            ))
            assert len(backend.prompts) == 1
            options = by_skill(backend.prompts[0])
            assert set(options) == {"LOOK", "MOVE"}
            assert all(c["goal_id"] == AREA_GOAL and c["action_motive"] == IDLE_VIEW
                       and c["score"] == .07 for c in options.values())
            if chosen is None:
                assert not world.operations
            else:
                assert [operation for operation, _ in world.operations] == [chosen]
                assert events(s, "RUN_ENDED")[0]["reason"] == (
                    "OBSERVED_FOCUS" if chosen == "LOOK" else "REJECTED"
                )

            # Sequence-only regrant of same axis after DEFER (or empty LOOK)
            # isn't a new view or an excuse to run the model again.
            world.source = world.sequence + 1
            for _ in range(16):
                clock.advance(10)
                await quiet_one(s, world)
            assert len(backend.prompts) == 1
        finally:
            stop.set()
            await asyncio.wait_for(worker, 2)

    asyncio.run(scenario())


@pytest.mark.parametrize(("threat", "candidate"), [(1, "both"), (None, "both"), (0, "none")])
def test_no_idle_without_positive_safety_and_a_new_available_view(tmp_path, threat, candidate):
    async def scenario():
        stop, worker, s, world, backend, clock = await open_idle(
            tmp_path, threat=threat, candidate=candidate,
        )
        try:
            for _ in range(8):
                clock.advance(10)
                await quiet_one(s, world)
            assert not backend.prompts and not world.operations
            if threat != 0:
                world.threat = 0
                await quiet_one(s, world)
                assert not backend.prompts  # A new safe wait starts now, not during uncertainty.
                clock.advance(10)
                await quiet_one(s, world)
                await until(lambda: s.execution.defers == 1)
                assert len(backend.prompts) == 1
        finally:
            stop.set()
            await asyncio.wait_for(worker, 2)

    asyncio.run(scenario())


def test_idle_is_opt_in_and_regular_walk_remains_ordinary(tmp_path):
    async def scenario():
        stop, worker, s, world, backend, clock = await open_idle(
            tmp_path, enabled=False, candidate="move",
        )
        try:
            await until(lambda: s.execution.defers == 1)
            assert s.execution.capability.idle_view is None
            option, = by_skill(backend.prompts[0]).values()
            assert option["skill"]["skill_id"] == "MOVE"
            assert "action_motive" not in option
            for _ in range(4):
                clock.advance(10)
                await quiet_one(s, world)
            assert len(backend.prompts) == 1
        finally:
            stop.set()
            await asyncio.wait_for(worker, 2)

    asyncio.run(scenario())
