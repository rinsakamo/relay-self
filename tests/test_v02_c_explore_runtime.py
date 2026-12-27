"""Exercise the opt-in shared exploration Goal through the real Runtime."""

import asyncio
from dataclasses import replace
from time import time_ns

import pytest

from relay_v02.look import LOOK_REASON
from relay_v02.perception import Frame, State
from relay_v02.plugins import Receipt
from relay_v02.storage import create
from relay_v02.walk import WalkView
from test_v02_a2 import until
from test_v02_b1_stop import events, started
from test_v02_c_walk_runtime import Flat, Trace, by_skill

EXPLORE = "exploration:OPEN_VIEW:self"


class RegionWorld(Flat):
    def __init__(self, hunger, bread, *, busy=False):
        super().__init__(walk=WalkView("forward"), hunger=hunger)
        self.bread = bread
        self.busy = busy

    def publish(self, *, probe=None, look=None):
        self.sequence += 1
        states = (
            State("BodyHealth", 20), State("BodyHunger", self.hunger),
            State("Inventory", self.bread, "bread"), State("Inventory", 0, "apple"),
            State("HandReady", 1), State("NearbyReady", 1), State("Threat", 0),
            State("Stationary", 1), State("Resting", 0), State("Sleeping", 0),
            State("BodyBusy", int(self.busy), "EAT"),
            State("StepTarget", self.source), State("StepOpen", 1 if self.source else None),
            State("AtStep", 0 if self.source else None),
        )
        self.frames.put_nowait(Frame(
            *self.identity, self.sequence, time_ns() // 1_000_000, states,
            native_probe=probe, look_focus=self.look if look is None else look,
            environment_features=(), walk=self.walk,
        ))
        return self.sequence


class GatherRegion(RegionWorld):
    def __init__(self, *, outcome="REJECTED", pickup=False, danger=False):
        super().__init__(20, 0)
        self.handlers["DIG"] = None
        if pickup:
            self.handlers["ACQUIRE"] = None
        self.target = "dig:" + "1" * 32
        self.pickup = pickup
        self.outcome = outcome
        self.dig_busy = False
        self.danger_after = danger
        self.danger = False

    async def observe(self):
        frame = await super().observe()
        offers = (("DIG", self.target),)
        if self.pickup:
            offers += (("ACQUIRE", "pickup:" + "2" * 32),)
        states = tuple(
            State("Threat", 1) if self.danger and item.type == "Threat" else item
            for item in frame.percepts
        ) + (State("BodyBusy", int(self.dig_busy), "DIG"),)
        return replace(frame, percepts=states, gather_offers=offers)

    async def operate(self, operation, target, ref):
        assert operation == "DIG" and target == self.target
        self.operations.append((operation, target))
        if self.outcome == "BUSY" or self.danger_after:
            self.dig_busy = self.outcome == "BUSY"
            self.danger = self.danger_after
            self.publish()
        return Receipt(ref, None, self.outcome)


class RegionTrace(Trace):
    def begin_question(self, *_args, **_kwargs):
        raise AssertionError("These tests only check the ordinary SELECT presentation")


def shared(options):
    return {skill for skill, row in by_skill(options).items() if row["goal_id"] == EXPLORE}


async def stable_frames(session, world):
    for _ in range(16):
        await quiet_one(session, world)


async def quiet_one(session, world):
    seq = world.publish()
    await session.perception.wait_through(seq)
    await asyncio.sleep(0)


@pytest.mark.parametrize(
    ("hunger", "bread", "busy", "expected_shared", "ordinary"),
    [
        (20, 0, False, {"LOOK", "MOVE"}, set()),
        (10, 0, False, {"LOOK", "MOVE"}, {"QUESTION"}),
        (10, 1, False, set(), {"EAT"}),
        (10, None, False, set(), set()),
        (10, 0, True, set(), set()),
    ],
)
def test_explore_activation_and_competition(tmp_path, hunger, bread, busy, expected_shared, ordinary):
    async def scenario():
        root = tmp_path / "self"
        create(root, "ふつうに観測する。", [])
        world, backend = RegionWorld(hunger, bread, busy=busy), RegionTrace()
        stop, worker, session = await started(root, backend, world, explore_regions=True)
        try:
            if expected_shared or ordinary:
                await until(lambda: session.execution.defers == 1)
            await stable_frames(session, world)
            assert len(backend.prompts) <= 1
            options = backend.prompts[0] if backend.prompts else {}
            assert shared(options) == expected_shared
            assert ordinary <= by_skill(options).keys()
            assert all(by_skill(options)[skill]["score"] == 0.07 for skill in expected_shared)
            if not expected_shared:
                assert not {"LOOK", "MOVE"} & by_skill(options).keys()
            assert not world.operations
        finally:
            stop.set()
            await asyncio.wait_for(worker, 2)
    asyncio.run(scenario())


@pytest.mark.parametrize("terminal", ["REJECTED", "EFFECT_AUTHORITY_RELEASED"])
def test_rejected_work_no_longer_masks_safe_exploration_or_retries(tmp_path, terminal):
    async def scenario():
        root = tmp_path / "self"
        create(root, "候補を見て進む。", [])
        world, backend = GatherRegion(outcome=terminal), RegionTrace(choose="DIG")
        stop, worker, session = await started(root, backend, world, explore_regions=True)
        try:
            await until(lambda: session.execution.defers == 1)
            first, second = backend.prompts
            assert by_skill(first).keys() == {"DIG"}
            assert by_skill(second).keys() == shared(second) == {"LOOK", "MOVE"}
            assert [e["reason"] for e in events(session, "RUN_ENDED")] == [terminal]
            if terminal == "EFFECT_AUTHORITY_RELEASED":
                assert events(session, "RUN_ENDED")[0]["outcome"] == "UNKNOWN"
            await stable_frames(session, world)
            assert len(backend.prompts) == 2
            assert session.execution.capability.area_status[0] == "IDLE"

            taken = world.target
            world.target = "dig:" + "3" * 32
            backend.choose = None
            await quiet_one(session, world)
            await until(lambda: session.execution.defers == 2)
            third = by_skill(backend.prompts[2])
            assert third.keys() == {"DIG"}
            assert third["DIG"]["skill"]["target"] == world.target != taken
            assert world.operations == [("DIG", taken)]
        finally:
            stop.set()
            await asyncio.wait_for(worker, 2)
    asyncio.run(scenario())


@pytest.mark.parametrize("guard", ["HOLD", "BUSY", "danger", "other-work"])
def test_existing_exploration_protections_after_dig_terminal(tmp_path, guard):
    async def scenario():
        root = tmp_path / "self"
        create(root, "身体と既存の仕事を優先する。", [])
        world = GatherRegion(
            outcome=guard if guard in ("HOLD", "BUSY") else "REJECTED",
            danger=guard == "danger", pickup=guard == "other-work",
        )
        backend = RegionTrace(choose="DIG")
        stop, worker, session = await started(root, backend, world, explore_regions=True)
        try:
            await until(lambda: len(events(session, "RUN_ENDED")) == 1)
            await stable_frames(session, world)
            assert all(not shared(options) for options in backend.prompts)
            if guard == "other-work":
                # Ordinary work still masks generic idle OPEN_VIEW, not the
                # independent, confirmed food-reserve need. Adding a weak
                # QUESTION must leave the real material PICKUP available.
                options = by_skill(backend.prompts[1])
                assert options.keys() == {"PICKUP", "QUESTION"}
                assert options["QUESTION"]["goal_id"] == "acquisition:KEEP_FOOD:self"
                assert options["QUESTION"]["score"] < options["PICKUP"]["score"]
            else:
                assert len(backend.prompts) == 1
            assert len(world.operations) == 1
            if guard == "BUSY":
                # A newer confirmed release wakes ordinary work, not exploration.
                backend.choose = None
                world.dig_busy = False
                await quiet_one(session, world)
                await until(lambda: session.execution.defers == 1)
                assert by_skill(backend.prompts[1]).keys() == {"DIG"}
                assert not shared(backend.prompts[1])
                assert len(world.operations) == 1
        finally:
            stop.set()
            await asyncio.wait_for(worker, 2)
    asyncio.run(scenario())


def test_empty_look_same_view_is_not_offered_again(tmp_path):
    async def scenario():
        root = tmp_path / "self"
        create(root, "手がかりを観測する。", [])
        world, backend = RegionWorld(20, 0), RegionTrace(choose="LOOK")
        stop, worker, session = await started(root, backend, world, explore_regions=True)
        try:
            await until(lambda: len(events(session, "RUN_ENDED")) == 1)
            assert events(session, "RUN_ENDED")[0]["reason"] == LOOK_REASON
            await stable_frames(session, world)
            assert shared(backend.prompts[0]) == {"LOOK", "MOVE"}
            assert all("LOOK" not in by_skill(options) for options in backend.prompts[1:])
            assert len(backend.prompts) <= 2
            assert [operation for operation, _ in world.operations] == ["LOOK"]
        finally:
            stop.set()
            await asyncio.wait_for(worker, 2)
    asyncio.run(scenario())


def test_confirmed_walk_can_offer_another_view_without_a_look_pose(tmp_path):
    async def scenario():
        root = tmp_path / "self"
        create(root, "周囲を無理なく確かめる。", [])
        world, backend = RegionWorld(20, 0), RegionTrace()
        world.look = None
        world.walk = WalkView("forward", origin_xz=(0., 0.), direction_xz=(0., -1.))
        stop, worker, session = await started(root, backend, world, explore_regions=True)
        try:
            await until(lambda: session.execution.defers == 1)
            await stable_frames(session, world)
            assert len(backend.prompts) == 1
            assert shared(backend.prompts[0]) == {"MOVE"}
            assert session.execution.capability.area_status[0] == "IDLE"
            assert not world.operations
        finally:
            stop.set()
            await asyncio.wait_for(worker, 2)
    asyncio.run(scenario())


@pytest.mark.parametrize("walk", [
    WalkView("forward", origin_xz=(0., 0.)),
    WalkView("forward", origin_xz=(float("nan"), 0.), direction_xz=(0., -1.)),
    WalkView("forward", origin_xz=(0., 0.), direction_xz=(0., -.2)),
])
def test_qualified_walk_requires_paired_finite_unit_telemetry(walk):
    from relay_v02.walk import valid_walk_view

    assert not valid_walk_view(walk)
