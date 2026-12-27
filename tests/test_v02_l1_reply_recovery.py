"""Ordinary Runtime: a usable recognition slot is not a successful decision."""

import asyncio
from dataclasses import replace

import pytest

from relay_v02.plugins import SurvivalWorld
from relay_v02.storage import create
from test_v02_a2 import until
from test_v02_b1_stop import ControlledBackend, events, started


async def fail(request, mode):
    if mode == "timeout":
        await asyncio.wait_for(request.stop_requested.wait(), 2)
        request.proof.set_result(True)
    else:
        request.reply.set_result("INVALID")


def identifier(backend, skill):
    return next(k for k, row in backend.prompts[-1]["options"].items() if (
        row == "DEFER" if skill == "DEFER" else row != "DEFER" and row["skill"]["skill_id"] == skill
    ))


async def quiet(session, world, count=20):
    for _ in range(count):
        await session.perception.wait_through(world.publish())
    await asyncio.sleep(.02)


@pytest.mark.parametrize("mode", ["timeout", "invalid"])
def test_one_fresh_decision_then_wait_for_changed_meter(tmp_path, mode):
    async def case():
        root = tmp_path / "self"
        create(root, "体調を整えたい。", [])
        world, backend = SurvivalWorld(health=20, threat=0), ControlledBackend()
        stop, worker, session = await started(root, backend, world, inference=.04 if mode == "timeout" else 1)
        cog = session.execution.cognition
        try:
            await until(lambda: len(backend.requests) == 1)
            first = cog.latest
            await fail(backend.requests[0], mode)
            await until(lambda: len(backend.requests) == 2)
            assert first["status"] == ("TIMEOUT" if mode == "timeout" else "INVALID_IDENTIFIER")
            assert cog.latest["input_sequence"] >= first["input_sequence"]
            assert backend.prompts[0]["options"] == backend.prompts[1]["options"]
            await fail(backend.requests[1], mode)
            await until(lambda: cog.phase == "IDLE")
            await quiet(session, world)
            assert len(backend.requests) == 2
            assert world.bread == 1 and not events(session, "SELECTED")
            assert not cog.slot.locked() and not session.execution.pending.is_set()
            assert {c.skill.skill_id for c in cog.context.presentable()} == {"EAT"}
            world.hunger = 11
            await session.perception.wait_through(world.publish())
            await until(lambda: len(backend.requests) == 3)
            await fail(backend.requests[2], mode)
            await until(lambda: len(backend.requests) == 4)
            assert backend.prompts[-1]["current"]["hunger"] == 11
            backend.requests[-1].reply.set_result(identifier(backend, "DEFER"))
            await until(lambda: session.execution.defers == 1)
            await quiet(session, world)
            assert len(backend.requests) == 4 and not events(session, "SELECTED")
        finally:
            stop.set()
            await asyncio.wait_for(worker, 2)
    asyncio.run(case())


@pytest.mark.parametrize("mode", ["timeout", "invalid"])
def test_fresh_decision_can_apply_current_eat(tmp_path, mode):
    async def case():
        root = tmp_path / "self"
        create(root, "体調を整えたい。", [])
        world, backend = SurvivalWorld(health=20, threat=0), ControlledBackend()
        stop, worker, session = await started(root, backend, world, inference=.04 if mode == "timeout" else 1)
        try:
            await until(lambda: len(backend.requests) == 1)
            await fail(backend.requests[0], mode)
            await until(lambda: len(backend.requests) == 2)
            backend.requests[-1].reply.set_result(identifier(backend, "EAT"))
            await until(lambda: any(r["skill_id"] == "EAT" for r in events(session, "RUN_ENDED")))
            assert world.bread == 0 and world.hunger > 12
            assert sum(r["skill_id"] == "EAT" for r in events(session, "SELECTED")) == 1
            if session.execution.cognition.slot.locked():
                backend.requests[-1].reply.set_result(identifier(backend, "DEFER"))
                await until(lambda: session.execution.cognition.phase == "IDLE")
        finally:
            stop.set()
            await asyncio.wait_for(worker, 2)
    asyncio.run(case())


class NearbyBackend(ControlledBackend):
    def begin_question(self, *_args, **_kwargs):
        raise AssertionError("Only SELECT is exercised here")


class NearbyWorld(SurvivalWorld):
    def __init__(self):
        super().__init__(health=20, hunger=20, bread=0, threat=0)
        self.kinds = ("sheep",)

    async def observe(self):
        return replace(await super().observe(), observed_entity_kinds=self.kinds)


def test_new_species_is_a_material_question_not_a_frame_id(tmp_path):
    async def case():
        root = tmp_path / "self"
        create(root, "新しい周囲を知りたい。", [])
        world, backend = NearbyWorld(), NearbyBackend()
        stop, worker, session = await started(root, backend, world)
        try:
            await until(lambda: len(backend.requests) == 1)
            await fail(backend.requests[0], "invalid")
            await until(lambda: len(backend.requests) == 2)
            await fail(backend.requests[1], "invalid")
            await until(lambda: session.execution.cognition.phase == "IDLE")
            await quiet(session, world)
            assert len(backend.requests) == 2
            world.kinds = ("pig",)
            await session.perception.wait_through(world.publish())
            await until(lambda: len(backend.requests) == 3)
            await fail(backend.requests[2], "invalid")
            await until(lambda: len(backend.requests) == 4)
            assert any("pig" in g["description"] for g in backend.prompts[-1]["goals"])
            backend.requests[-1].reply.set_result(identifier(backend, "DEFER"))
            await until(lambda: session.execution.defers == 1)
            await quiet(session, world)
            assert len(backend.requests) == 4
        finally:
            stop.set()
            await asyncio.wait_for(worker, 2)
    asyncio.run(case())


@pytest.mark.parametrize("mode", ["timeout", "invalid"])
def test_independent_restoration_reopens_failure_bound_without_polling(tmp_path, mode):
    from test_v02_choice_restoration import Body

    async def case():
        root = tmp_path / "self"
        create(root, "体調を整えたい。", [])
        world = Body(("EAT",), hunger=12, bread=1)
        backend = ControlledBackend()
        stop, worker, session = await started(
            root, backend, world, inference=.04 if mode == "timeout" else 1
        )
        cog = session.execution.cognition
        try:
            await until(lambda: len(backend.requests) == 1)
            await fail(backend.requests[-1], mode)
            await until(lambda: len(backend.requests) == 2)
            await fail(backend.requests[-1], mode)
            await until(lambda: cog.phase == "IDLE")
            await quiet(session, world)
            assert len(backend.requests) == 2
            world.hand = 0
            await session.perception.wait_through(world.publish())
            await quiet(session, world)
            assert len(backend.requests) == 2 and not cog.context.presentable()
            world.hand = 1
            await session.perception.wait_through(world.publish())
            await until(lambda: len(backend.requests) == 3)
            await fail(backend.requests[-1], mode)
            await until(lambda: len(backend.requests) == 4)
            assert backend.prompts[0]["options"] == backend.prompts[3]["options"]
            await fail(backend.requests[-1], mode)
            await until(lambda: cog.phase == "IDLE")
            await quiet(session, world)
            assert len(backend.requests) == 4
            assert {c.skill.skill_id for c in cog.context.presentable()} == {"EAT"}
            assert not session.execution.pending.is_set() and not events(session, "SELECTED")
        finally:
            stop.set()
            await asyncio.wait_for(worker, 2)

    asyncio.run(case())


def test_old_failure_during_change_does_not_consume_new_opportunity(tmp_path):
    async def case():
        root = tmp_path / "self"
        create(root, "体調を整えたい。", [])
        world, backend = SurvivalWorld(health=20, threat=0), ControlledBackend()
        stop, worker, session = await started(root, backend, world)
        cog = session.execution.cognition
        try:
            await until(lambda: len(backend.requests) == 1)
            await fail(backend.requests[-1], "invalid")
            await until(lambda: len(backend.requests) == 2)
            world.hunger = 11
            await session.perception.wait_through(world.publish())
            await fail(backend.requests[-1], "invalid")
            await until(lambda: len(backend.requests) == 3)
            assert backend.prompts[-1]["current"]["hunger"] == 11
            await fail(backend.requests[-1], "invalid")
            await until(lambda: len(backend.requests) == 4)
            await fail(backend.requests[-1], "invalid")
            await until(lambda: cog.phase == "IDLE")
            await quiet(session, world)
            assert len(backend.requests) == 4
            assert not events(session, "SELECTED") and not session.execution.pending.is_set()
        finally:
            stop.set()
            await asyncio.wait_for(worker, 2)

    asyncio.run(case())
