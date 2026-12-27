"""Exercise an explicitly enabled waiting episode at the actual Runtime/CLI boundary."""

import asyncio
from dataclasses import replace
from math import pi

import pytest

from relay_v02.area_exploration import IDLE_VIEW
from relay_v02.cli import config
from relay_v02.perception import State
from relay_v02.plugins import Receipt
from relay_v02.storage import create
from test_v02_a2 import until
from test_v02_b1_stop import ControlledBackend, events, started
from test_v02_c_explore_runtime import GatherRegion, RegionTrace, RegionWorld, quiet_one, shared
from test_v02_c_walk_runtime import by_skill


class Clock:
    t = 0.0

    def __call__(self):
        return self.t


async def frame_at(session, world, clock, value):
    clock.t = value
    await quiet_one(session, world)
    await asyncio.sleep(0)


def test_prior_declined_work_waits_then_legitimate_separate_open_view(tmp_path):
    async def run():
        create(tmp_path / "self", "観測から判断する。", [])
        world, trace, clock = GatherRegion(), RegionTrace(), Clock()
        stop, worker, session = await started(
            tmp_path / "self", trace, world, idle_explore_seconds=10, idle_clock=clock,
        )
        try:
            await until(lambda: session.execution.defers == 1)
            assert by_skill(trace.prompts[0]).keys() == {"DIG"}
            await frame_at(session, world, clock, 9.9)
            assert len(trace.prompts) == 1
            await frame_at(session, world, clock, 10)
            await until(lambda: session.execution.defers == 2)
            assert shared(trace.prompts[1]) == {"LOOK", "MOVE"}
            assert by_skill(trace.prompts[1]).keys() == {"LOOK", "MOVE"}
            assert all(c["action_motive"] == IDLE_VIEW for c in by_skill(trace.prompts[1]).values())
            for t in (11, 30, 200):
                await frame_at(session, world, clock, t)
            assert len(trace.prompts) == 2 and not world.operations
        finally:
            stop.set()
            await asyncio.wait_for(worker, 3)
    asyncio.run(run())


class HeldGather(GatherRegion):
    def __init__(self):
        super().__init__()
        self.started_dig, self.release = asyncio.Event(), asyncio.Event()

    async def operate(self, operation, target, ref):
        self.operations.append((operation, target))
        assert operation == "DIG"
        self.started_dig.set()
        await self.release.wait()
        return Receipt(ref, None, "REJECTED")


def test_active_gather_does_not_accumulate_wait_time(tmp_path):
    async def run():
        root = tmp_path / "self"
        create(root, "作業中に別のことはしない。", [])
        world, trace, clock = HeldGather(), RegionTrace(choose="DIG"), Clock()
        stop, worker, session = await started(root, trace, world, idle_explore_seconds=10, idle_clock=clock)
        try:
            await asyncio.wait_for(world.started_dig.wait(), 1)
            await frame_at(session, world, clock, 60)
            assert len(trace.prompts) == 1
            world.release.set()
            await until(lambda: bool(events(session, "RUN_ENDED")))
            await frame_at(session, world, clock, 61)
            await frame_at(session, world, clock, 70)
            assert len(trace.prompts) == 1
            await frame_at(session, world, clock, 71)
            await until(lambda: session.execution.defers == 1)
            assert shared(trace.prompts[1]) == {"LOOK", "MOVE"}
            assert len(world.operations) == 1
        finally:
            world.release.set()
            stop.set()
            await asyncio.wait_for(worker, 3)
    asyncio.run(run())


class DangerDuring(RegionWorld):
    danger = 0

    async def observe(self):
        frame = await super().observe()
        return replace(frame, percepts=tuple(
            State("Threat", self.danger) if p.type == "Threat" else p for p in frame.percepts
        ))


@pytest.mark.parametrize("invalidation", ["threat", "revoked"])
def test_idle_look_is_rechecked_after_l1(tmp_path, invalidation):
    async def run():
        root = tmp_path / "self"
        create(root, "安全を確認する。", [])
        world, trace, clock = DangerDuring(20, 0), ControlledBackend(), Clock()
        world.walk = world.source = None  # Only LOOK can be offered.
        stop, worker, session = await started(root, trace, world, idle_explore_seconds=10, idle_clock=clock)
        try:
            await frame_at(session, world, clock, 10)
            await until(lambda: len(trace.requests) == 1)
            prompt = trace.prompts[0]
            label = next(k for k, v in prompt["options"].items() if v != "DEFER")
            assert prompt["options"][label]["action_motive"] == IDLE_VIEW
            if invalidation == "threat":
                world.danger = 1
            else:
                world.look = None
            await frame_at(session, world, clock, 11)
            trace.requests[0].reply.set_result(label)
            await until(lambda: session.execution.cognition.phase == "IDLE")
            for t in (12, 20, 100):
                await frame_at(session, world, clock, t)
            assert not world.operations
            assert not events(session, "SELECTED")
            assert len(trace.requests) == 1
        finally:
            for row in trace.requests:
                if not row.reply.done():
                    row.reply.set_result("B")
                if not row.proof.done():
                    row.proof.set_result(True)
            stop.set()
            await asyncio.wait_for(worker, 3)
    asyncio.run(run())


@pytest.mark.parametrize("field", ["0", "-1", "true", "\"slow\"", "inf", "nan", "601"])
def test_cli_rejects_invalid_idle_delay(tmp_path, field):
    path = tmp_path / "relay.toml"
    path.write_text('directory="self"\nworld="mock"\n' f"idle_explore_seconds={field}\n")
    with pytest.raises(ValueError, match="idle_explore_seconds"):
        config(path, False)


def test_cli_config_threads_opt_in_only_when_present(tmp_path):
    path = tmp_path / "relay.toml"
    body = 'directory="self"\nworld="mock"\n'
    for extra in ("", "idle_explore_seconds=15\n"):
        path.write_text(body + extra)
        options = {}
        config(path, False, launch_options=options)
        assert options.get("idle_explore_seconds") == (15 if extra else None)


def test_immediate_shortage_unchanged_and_same_deferred_view_not_relabeled(tmp_path):
    async def run():
        root = tmp_path / "self"
        create(root, "前に見送った方向は繰り返さない。", [])
        now, backend, world = Clock(), RegionTrace(), RegionWorld(10, 0)
        world.source = world.walk = None
        stop, worker, session = await started(root, backend, world, idle_explore_seconds=10, idle_clock=now)
        try:
            # The independent confirmed missing-food mode still runs at t=0.
            await until(lambda: session.execution.defers == 1)
            first = by_skill(backend.prompts[0])
            assert first.keys() == {"LOOK", "QUESTION"}
            assert "action_motive" not in first["LOOK"]
            initial_direction = first["LOOK"]["skill"]["target"]

            world.hunger = 20
            await frame_at(session, world, now, 10)
            await frame_at(session, world, now, 30)
            assert len(backend.prompts) == 1
            assert not world.operations

            # New bearing arrives as a normal, legitimate pre-existing Body offer.
            world.look = replace(world.look, yaw=pi / 2)
            await frame_at(session, world, now, 31)
            await until(lambda: session.execution.defers == 2)
            second = by_skill(backend.prompts[1])
            assert second.keys() == {"LOOK"}
            assert second["LOOK"]["action_motive"] == IDLE_VIEW
            assert second["LOOK"]["skill"]["target"] != initial_direction
            await frame_at(session, world, now, 100)
            assert len(backend.prompts) == 2 and not world.operations
        finally:
            stop.set()
            await asyncio.wait_for(worker, 3)
    asyncio.run(run())
