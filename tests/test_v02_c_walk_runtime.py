"""CPU regressions for independent perception and bounded walking offers."""

import asyncio
import json
from dataclasses import replace
from time import time_ns

import pytest

from relay_v02.look import LOOK_REASON, LookEntity, LookView
from relay_v02.perception import Frame, State
from relay_v02.plugins import MockBackend, MockWorldBody, ObservedReceipt, Receipt
from relay_v02.storage import create
from relay_v02.walk import WalkView
from test_v02_a2 import until
from test_v02_b1_stop import events, started


class Trace(MockBackend):
    def __init__(self, *, choose=None):
        self.choose = choose
        self.prompts = []

    async def select(self, prompt, identifiers):
        options = json.loads(prompt)["options"]
        self.prompts.append(options)
        assert tuple(options) == identifiers
        return next(
            (key for key, row in options.items()
             if row != "DEFER" and row["skill"]["skill_id"] == self.choose),
            identifiers[-1],
        )


def by_skill(options):
    return {row["skill"]["skill_id"]: row for row in options.values() if row != "DEFER"}


class Flat(MockWorldBody):
    native_session = "cpu-world"

    def __init__(self, *, walk=None, look=True, move=True, hunger=20, sheep=False):
        super().__init__()
        self.handlers = dict.fromkeys({"EAT"} | ({"LOOK"} if look else set()) | ({"MOVE"} if move else set()))
        self.walk = walk
        self.source = 1 if walk is not None else None
        self.hunger = hunger
        self.sheep = sheep
        self.look = LookView("minecraft:overworld", 1, 0, (0, 64, 0)) if look else None
        self.operations = []

    @property
    def serialized_operations(self):
        # Match LiveBody's one physical slot for concurrent LOOK and MOVE.
        return frozenset(self.handlers)

    def publish(self, *, probe=None, look=None):
        self.sequence += 1
        states = (
            State("BodyHealth", 20), State("BodyHunger", self.hunger), State("Inventory", 1, "bread"),
            State("HandReady", 1), State("NearbyReady", 1),
            State("StepTarget", self.source), State("StepOpen", 1 if self.source else None),
            State("AtStep", 0 if self.source else None),
        )
        self.frames.put_nowait(Frame(
            *self.identity, self.sequence, time_ns() // 1_000_000, states,
            native_probe=probe, look_focus=self.look if look is None else look,
            environment_features=(), walk=self.walk,
        ))
        return self.sequence

    def offer(self, walk):
        self.walk = walk
        self.source = self.sequence + 1 if walk is not None else None
        return self.publish()

    async def operate(self, operation, target, ref):
        self.operations.append((operation, target))
        if operation == "MOVE":
            return Receipt(ref, None, "REJECTED")
        assert operation == "LOOK"
        before = self.publish(probe=f"{ref.request_id}:before")
        self.sequence += 1  # A native ACK is not a perception frame.
        ack = self.sequence
        after = self.publish(
            probe=f"{ref.request_id}:after:0",
            look=replace(self.look, witness=f"{ref.request_id}:before",
                         entities=(LookEntity(11, 1, "sheep", (0, 64, -23)),) if self.sheep else ()),
        )
        return ObservedReceipt(
            ref, after, LOOK_REASON, operation, target, self.native_session,
            before, ack, None, "SUCCESS",
        )


async def quiet(session, world):
    for _ in range(16):
        seq = world.publish()
    await session.perception.wait_through(seq)
    await asyncio.sleep(0)
    return seq


def test_empty_look_does_not_leave_walkable_flat_ground_without_a_choice(tmp_path):
    async def scenario():
        world, backend = Flat(walk=WalkView("forward")), Trace(choose="LOOK")
        root = tmp_path / "self"
        create(root, "慎重に探索する。", [])
        stop, worker, session = await started(root, backend, world)
        try:
            await until(lambda: len(backend.prompts) >= 2 and session.execution.defers == 1)
            first, second = map(by_skill, backend.prompts)
            assert first.keys() == {"MOVE", "LOOK"}
            assert first["LOOK"]["score"] > first["MOVE"]["score"] == 0.06
            assert second.keys() == {"MOVE"} and second["MOVE"]["score"] == 0.06
            assert "DEFER" in backend.prompts[1].values()
            assert [(row["skill_id"], row["reason"]) for row in events(session, "RUN_ENDED")] == [
                ("LOOK", LOOK_REASON),
            ]
            await quiet(session, world)
            assert len(backend.prompts) == 2
        finally:
            stop.set()
            await asyncio.wait_for(worker, 2)
    asyncio.run(scenario())


@pytest.mark.parametrize("sheep", [False, True])
def test_no_new_walk_without_the_world_body_offer_even_if_look_sees_an_entity(tmp_path, sheep):
    async def scenario():
        world, backend = Flat(sheep=sheep), Trace(choose="LOOK")
        root = tmp_path / "self"
        create(root, "観測と推測を分ける。", [])
        stop, worker, session = await started(root, backend, world)
        try:
            await until(lambda: len(events(session, "RUN_ENDED")) == 1)
            assert events(session, "RUN_ENDED")[0]["reason"] == LOOK_REASON
            await quiet(session, world)
            assert len(backend.prompts) == 1 and by_skill(backend.prompts[0]).keys() == {"LOOK"}
            assert not any(c.skill.operation == "MOVE" for c in session.execution.capability.candidates())
            assert [op for op, _ in world.operations] == ["LOOK"]
        finally:
            stop.set()
            await asyncio.wait_for(worker, 2)
    asyncio.run(scenario())


def test_same_open_meter_new_world_offer_wakes_once_and_ordinary_goal_stays_weak(tmp_path):
    async def scenario():
        world, backend = Flat(walk=WalkView("forward"), look=False, hunger=10), Trace()
        root = tmp_path / "self"
        create(root, "お腹が空いたら気にする。", [])
        stop, worker, session = await started(root, backend, world)
        try:
            await until(lambda: session.execution.defers == 1)
            first = by_skill(backend.prompts[0])
            assert first.keys() == {"MOVE", "EAT"}
            assert first["MOVE"]["score"] == 0.06 < first["EAT"]["score"]
            await quiet(session, world)
            assert len(backend.prompts) == 1
            old = session.perception.get("StepTarget").state.value
            seq = world.offer(WalkView("left", "nearby", "sheep"))
            await session.perception.wait_through(seq)
            await until(lambda: session.execution.defers == 2)
            second = by_skill(backend.prompts[1])
            assert second.keys() == {"MOVE"}  # The unchanged EAT was already declined.
            assert any(c.skill.operation == "EAT" for c in session.execution.capability.candidates())
            assert second["MOVE"]["skill"]["target"] == f"step:{seq}"
            assert session.perception.get("StepTarget").state.value != old
            assert session.perception.get("StepOpen").state.value == 1
            await quiet(session, world)
            assert len(backend.prompts) == 2 and not world.operations
        finally:
            stop.set()
            await asyncio.wait_for(worker, 2)
    asyncio.run(scenario())


def test_failed_move_same_source_does_not_start_again(tmp_path):
    async def scenario():
        world, backend = Flat(walk=WalkView("forward"), look=False), Trace(choose="MOVE")
        root = tmp_path / "self"
        create(root, "行動の結果を見る。", [])
        stop, worker, session = await started(root, backend, world)
        try:
            await until(lambda: len(events(session, "RUN_ENDED")) == 1)
            assert events(session, "RUN_ENDED")[0]["reason"] == "REJECTED"
            await quiet(session, world)
            assert world.operations == [("MOVE", "step:1")]
            assert len(backend.prompts) == 1
        finally:
            stop.set()
            await asyncio.wait_for(worker, 2)
    asyncio.run(scenario())


def test_legacy_move_projects_normally_when_directional_view_is_withdrawn(tmp_path):
    async def scenario():
        world, backend = Flat(walk=WalkView("forward"), look=False), Trace()
        root = tmp_path / "self"
        create(root, "周囲を確かめる。", [])
        stop, worker, session = await started(root, backend, world)
        try:
            await until(lambda: session.execution.defers == 1)
            assert by_skill(backend.prompts[0])["MOVE"]["score"] == 0.06
            world.walk, world.source = None, world.sequence + 1
            seq = world.publish()
            await session.perception.wait_through(seq)
            await until(lambda: session.execution.defers == 2)
            old_mode = by_skill(backend.prompts[1])["MOVE"]
            assert old_mode["score"] == 0.2
            assert old_mode["skill"]["target"] == f"step:{seq}"
            assert session.perception.get("StepOpen").state.value == 1
            await quiet(session, world)
            assert len(backend.prompts) == 2 and not world.operations
        finally:
            stop.set()
            await asyncio.wait_for(worker, 2)
    asyncio.run(scenario())
