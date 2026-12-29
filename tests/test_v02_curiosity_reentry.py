"""Expired current evidence must not silently spend unconsidered novelty."""

import asyncio
from dataclasses import replace

import pytest

from relay_v02.decision import CURIOSITY_GOAL, Schema
from relay_v02.observations import EnvironmentFeature, ObservedBlock, ObservedObjects
from relay_v02.perception import Frame, State
from relay_v02.storage import create
from test_v02_a2 import until
from test_v02_b1_stop import events, started
from test_v02_choice_restoration import Backend, Body, choices, unchanged


@pytest.mark.parametrize("kind", ["entity", "feature", "block"])
@pytest.mark.parametrize("considered", [False, True])
def test_visibility_gap_is_not_novelty_consumption(kind, considered):
    goals = []
    schema = Schema(goals.append)

    def observe(seq, visible):
        frame = Frame(
            "self", "run", seq, seq,
            (State("BodyHealth", 20), State("BodyHunger", 20)),
            observed_entity_kinds=("pig",) if visible and kind == "entity" else (),
            environment_features=(EnvironmentFeature("water", "left", 2),)
            if visible and kind == "feature" else (),
            observed_objects=ObservedObjects("world", 1, (ObservedBlock(0, 64, 0, "stone"),), ())
            if visible and kind == "block" else None,
        )
        schema.observe_surroundings(frame)

    observe(1, True)
    original = schema._novelty
    assert original is not None
    if considered:
        schema.mark_novelty(original)  # L1 acknowledged the fitted option.
    observe(2, False)
    assert schema._novelty is None
    observe(3, True)
    if considered:
        assert schema._novelty is None
    else:
        recovered = schema._novelty
        assert recovered is not None and recovered.sequence == 3
        assert schema._novelty_key(recovered) == schema._novelty_key(original)
        observe(4, True)
        assert schema._novelty is recovered
        schema.finish_novelty(recovered.sequence)
        observe(5, False)
        observe(6, True)
        assert schema._novelty is None


class UnfeaturedBody(Body):
    async def observe(self):
        return replace(await super().observe(), observed_objects=None)


@pytest.mark.parametrize("considered", [False, True])
def test_normal_runtime_pages_novelty_then_keeps_considered_resight_quiet(tmp_path, considered):
    async def exercise():
        root = tmp_path / "self"
        create(root, "体力を守り、余裕があれば近くの動物を確かめたい。", [])
        if considered:
            world = UnfeaturedBody((), kinds=("pig",))
            backend = Backend()
        else:
            world = UnfeaturedBody(("EAT", "REST"), health=16, hunger=12, bread=1, kinds=("pig",))
            backend = Backend("DEFER", "QUESTION", admitted=True)
        stop, worker, session = await started(root, backend, world)
        try:
            cap = session.execution.capability
            await until(lambda: session.execution.defers == 1)
            if not considered:
                # The unpresented lower-priority question gets its ordinary
                # turn immediately after EAT/REST are declined.
                await asyncio.wait_for(backend.start_question.wait(), 2)
                backend.finish_question.set()
                await until(lambda: len(events(session, "RUN_ENDED")) == 1)
                assert choices(backend)[:2] == [["EAT", "REST"], ["QUESTION"]]
                row = events(session, "RUN_ENDED")[0]
                assert row["reason"] == "QUESTION_REGISTERED"
                assert session.memory.inspect(row["question_id"])["payload"]["observation"][
                    "observed_nearby_kind"] == "pig"
                assert backend.admissions == [True] and not world.writes
            else:
                assert choices(backend) == [["QUESTION"]]
            world.kinds = ()
            await session.perception.wait_through(world.publish())
            assert cap.curiosity_question() is None
            world.kinds = ("pig",)
            await session.perception.wait_through(world.publish())
            assert cap.curiosity_question() is None
            await unchanged(session, world)
            before = len(backend.prompts)
            assert before in ((1,) if considered else (2, 3))
            assert all(set(row) <= {"REST", "EAT"} for row in choices(backend)[2:])
            for kinds in ((), ("pig",), ("pig",)):
                world.kinds = kinds
                await session.perception.wait_through(world.publish())
            await unchanged(session, world)
            assert len(backend.prompts) == before
        finally:
            backend.finish_question.set()
            stop.set()
            await asyncio.wait_for(worker, 2)

    asyncio.run(exercise())


@pytest.mark.parametrize("same_world", [False, True])
def test_late_defer_only_acknowledges_novelty_in_its_scope(tmp_path, same_world):
    from test_v02_curiosity_question import QuestionWire

    class ScopedBody(Body):
        async def observe(self):
            return replace(await super().observe(), observed_objects=ObservedObjects(
                self.world, 1, (), (), adjacent_walls=(ObservedBlock(1, 64, 0, "stone"),),
            ))

    async def exercise():
        root = tmp_path / "self"
        create(root, "観測を大切にする。", [])
        world = ScopedBody((), kinds=("pig",))
        backend = QuestionWire(pause="decision", defer_every=True)
        stop, worker, session = await started(root, backend, world)
        try:
            await until(backend.paused.is_set)
            cap = session.execution.capability
            scope = cap.motive_scope()
            assert scope is not None
            old = cap.goals[CURIOSITY_GOAL]
            world.world, world.kinds = (world.world if same_world else "minecraft:other"), ()
            await session.perception.wait_through(world.publish())
            world.kinds = ("pig",)
            await session.perception.wait_through(world.publish())
            assert (cap.motive_scope() == scope) is same_world
            assert cap.goals[CURIOSITY_GOAL].sequence > old.sequence
            backend.release.set()
            expected = 1 if same_world else 2
            await until(lambda: session.execution.defers == expected)
            await unchanged(session, world)
            assert len(backend.selects) == expected and not backend.requests
            assert [p["goals"][0]["sequence"] for p in backend.selects] == (
                [old.sequence] if same_world else [old.sequence, cap.goals[CURIOSITY_GOAL].sequence]
            )
        finally:
            backend.release.set()
            stop.set()
            await asyncio.wait_for(worker, 2)

    asyncio.run(exercise())
