"""Only a featured positive subject spends novelty, through ordinary Runtime."""

import asyncio
import json
import math
from dataclasses import replace

from relay_v02.decision import CURIOSITY_GOAL
from relay_v02.look import LOOK_REASON, LookEntity
from relay_v02.observations import EnvironmentFeature
from relay_v02.plugins import ObservedReceipt
from relay_v02.storage import create
from test_v02_a2 import until
from test_v02_b1_stop import events, started
from test_v02_c2_question import QuestionBackend
from test_v02_c_explore_runtime import RegionWorld, quiet_one
from test_v02_curiosity_question import QuestionWire
from test_v02_exploration_observation import SeenWorld


def question_kinds(backend):
    return [
        json.loads(call["messages"][1]["content"])["observed_nearby_kind"]
        for call in backend.requests
    ]


def test_simultaneous_normal_kinds_stay_available_after_real_question(tmp_path):
    async def exercise():
        root = tmp_path / "self"
        create(root, "一つずつ周辺の動物を確かめたい。", [])
        world = SeenWorld(("pig", "cow"), health=20, hunger=20, bread=0)
        backend = QuestionWire()
        stop, worker, session = await started(root, backend, world)
        try:
            cap = session.execution.capability
            await until(lambda: len(events(session, "RUN_ENDED")) == 1)
            assert question_kinds(backend) == ["pig"]
            assert cap.goals[CURIOSITY_GOAL].observed_kind == "pig"
            # Recipient gets fresh current evidence of the unfeatured type
            # after the first selected QUESTION really completed.
            await session.perception.wait_through(world.publish())
            await until(lambda: len(events(session, "RUN_ENDED")) == 2)
            assert question_kinds(backend) == ["pig", "cow"]
            for _ in range(3):
                await session.perception.wait_through(world.publish())
            assert len(backend.selects) == len(backend.requests) == 2
            assert cap.curiosity_question() is None
        finally:
            stop.set()
            await asyncio.wait_for(worker, 2)
    asyncio.run(exercise())


def test_defer_does_not_spend_or_promote_unfeatured_kind_until_loss(tmp_path):
    async def exercise():
        root = tmp_path / "self"
        create(root, "今あるものを確かめたい。", [])
        world = SeenWorld(("pig", "cow"), health=20, hunger=20, bread=0)
        backend = QuestionWire(defer=True)
        stop, worker, session = await started(root, backend, world)
        try:
            cap = session.execution.capability
            await until(lambda: session.execution.defers == 1)
            original = cap.goals[CURIOSITY_GOAL]
            assert original.observed_kind == "pig"
            for kinds in (("pig", "cow"), ("cow", "pig"), ("pig", "cow")):
                world.kinds = kinds
                await session.perception.wait_through(world.publish())
                assert cap.goals[CURIOSITY_GOAL] is original
            assert len(backend.selects) == 1 and not backend.requests
            world.kinds = ("cow",)
            await session.perception.wait_through(world.publish())
            await until(lambda: len(events(session, "RUN_ENDED")) == 1)
            assert question_kinds(backend) == ["cow"]
            world.kinds = ("cow", "pig")
            await session.perception.wait_through(world.publish())
            assert len(backend.selects) == 2 and len(backend.requests) == 1
        finally:
            stop.set()
            await asyncio.wait_for(worker, 2)
    asyncio.run(exercise())


class MultiLookWorld(RegionWorld):
    async def operate(self, operation, target, ref):
        assert operation == "LOOK"
        self.operations.append((operation, target))
        before = self.publish(probe=f"{ref.request_id}:before")
        self.sequence += 1
        ack = self.sequence
        yaw = self.look.yaw
        rows = tuple(
            LookEntity(i, 1, kind, (-math.sin(yaw) * dist, 64, -math.cos(yaw) * dist))
            for i, kind, dist in ((11, "sheep", 23), (12, "cow", 24))
        )
        after = self.publish(
            probe=f"{ref.request_id}:after:0",
            look=replace(self.look, witness=f"{ref.request_id}:before", entities=rows),
        )
        return ObservedReceipt(
            ref, after, LOOK_REASON, operation, target, self.native_session,
            before, ack, None, "SUCCESS",
        )


def test_unfeatured_look_kind_requires_another_real_observation(tmp_path):
    async def exercise():
        root = tmp_path / "self"
        create(root, "方向を変えて動物の気配を調べたい。", [])
        world = MultiLookWorld(20, 0)
        world.walk = world.source = None
        backend = QuestionBackend()
        stop, worker, session = await started(root, backend, world, explore_regions=True)
        try:
            await until(lambda: len(events(session, "RUN_ENDED")) == 2)
            first = json.loads(backend.requests[0]["messages"][1]["content"])["goal"]
            assert first["observed_look"]["subject"]["kind"] == "sheep"
            for _ in range(3):
                await quiet_one(session, world)
            assert len(backend.requests) == 1  # No fabricated live observation of distant cow.
            world.look = replace(world.look, yaw=math.pi / 2)
            await quiet_one(session, world)
            await until(lambda: len(events(session, "RUN_ENDED")) == 4)
            second = json.loads(backend.requests[1]["messages"][1]["content"])["goal"]
            assert second["observed_look"]["subject"]["kind"] == "cow"
            assert (second["observed_look"]["sample_sequence"]
                    > first["observed_look"]["sample_sequence"])
            assert [r[0] for r in world.operations] == ["LOOK", "LOOK"]
            for _ in range(3):
                await quiet_one(session, world)
            assert len(backend.requests) == 2
        finally:
            stop.set()
            await asyncio.wait_for(worker, 2)
    asyncio.run(exercise())


def test_correlated_look_may_replace_an_unconsumed_ordinary_novelty(tmp_path):
    class WithNearbyPig(MultiLookWorld):
        async def observe(self):
            return replace(await super().observe(), observed_entity_kinds=("pig",))

    async def exercise():
        root = tmp_path / "self"
        create(root, "近くの動物と遠くの気配を確かめたい。", [])
        world = WithNearbyPig(20, 0)
        world.walk = world.source = None
        backend = QuestionBackend()
        post = backend._http

        def look_first(path, payload=None):
            result = post(path, payload)
            if path == "/v1/chat/completions" and "grammar" in payload and len(backend.selects) == 1:
                options = backend.selects[0]["options"]
                assert any(row != "DEFER" and row["skill"]["skill_id"] == "QUESTION"
                           for row in options.values())
                result["choices"][0]["message"]["content"] = next(
                    key for key, row in options.items()
                    if row != "DEFER" and row["skill"]["skill_id"] == "LOOK"
                )
            return result

        backend._http = look_first
        stop, worker, session = await started(root, backend, world)
        try:
            await until(lambda: len(events(session, "RUN_ENDED")) == 2)
            goal = json.loads(backend.requests[0]["messages"][1]["content"])["goal"]
            assert goal["observed_look"]["subject"]["kind"] == "sheep"
            assert [r[0] for r in world.operations] == ["LOOK"]
        finally:
            stop.set()
            await asyncio.wait_for(worker, 2)
    asyncio.run(exercise())


def test_genuine_later_novel_type_replaces_pending_but_view_jitter_does_not(tmp_path):
    async def exercise():
        root = tmp_path / "self"
        create(root, "新しいものを確かめたい。", [])
        world = SeenWorld(("pig", "cow"), health=20, hunger=20, bread=0)
        backend = QuestionWire(defer_every=True)
        stop, worker, session = await started(root, backend, world)
        try:
            cap = session.execution.capability
            await until(lambda: session.execution.defers == 1)
            original = cap.goals[CURIOSITY_GOAL]
            for kinds in (("pig",), ("cow", "pig")):
                # Re-entry of the initially unfeatured cow is not a fresh
                # first encounter while the pig opening still stands.
                world.kinds = kinds
                await session.perception.wait_through(world.publish())
                assert cap.goals[CURIOSITY_GOAL] is original
            assert len(backend.selects) == 1
            world.kinds = ("pig", "cow", "sheep")
            await session.perception.wait_through(world.publish())
            await until(lambda: session.execution.defers == 2)
            assert cap.goals[CURIOSITY_GOAL].observed_kind == "sheep"
            for _ in range(4):
                await session.perception.wait_through(world.publish())
            assert len(backend.selects) == 2 and not backend.requests
        finally:
            stop.set()
            await asyncio.wait_for(worker, 2)
    asyncio.run(exercise())


def test_observed_feature_does_not_vanish_after_first_entity_question(tmp_path):
    class WithWater(SeenWorld):
        async def observe(self):
            return replace(
                await super().observe(),
                environment_features=(EnvironmentFeature("water", "left", 2),),
            )

    async def exercise():
        root = tmp_path / "self"
        create(root, "新しい地形や動物を確かめたい。", [])
        world = WithWater(("pig",), health=20, hunger=20, bread=0)
        backend = QuestionBackend()
        stop, worker, session = await started(root, backend, world)
        try:
            await until(lambda: len(events(session, "RUN_ENDED")) == 1)
            await session.perception.wait_through(world.publish())
            await until(lambda: len(events(session, "RUN_ENDED")) == 2)
            inputs = [json.loads(call["messages"][1]["content"]) for call in backend.requests]
            assert inputs[0]["observed_nearby_kind"] == "pig"
            assert inputs[1]["goal"]["observed_environment"]["kind"] == "water"
            assert all(row["reason"] == "QUESTION_REGISTERED" for row in events(session, "RUN_ENDED"))
            for _ in range(5):
                await session.perception.wait_through(world.publish())
            assert len(backend.requests) == len(backend.selects) == 2
        finally:
            stop.set()
            await asyncio.wait_for(worker, 2)

    asyncio.run(exercise())


def test_late_observed_type_remains_eligible_after_bounded_novelty_history():
    from relay_v02.decision import Schema
    from relay_v02.observations import ObservedBlock, ObservedObjects
    from relay_v02.perception import Frame, State

    for mode in ("entity", "terrain"):
        emitted = []
        schema = Schema(lambda goal: emitted.append(goal))
        def observed(seq, kind):
            frame = Frame("self", "run", seq, seq,
                          (State("BodyHealth", 20), State("BodyHunger", 20)),
                          observed_entity_kinds=(kind,) if mode == "entity" else (),
                          observed_objects=ObservedObjects("world", 1,
                              (ObservedBlock(0, 64, 0, kind),), ()) if mode == "terrain" else None)
            schema.observe_surroundings(frame)
        for seq in range(1, 262):
            observed(seq, f"unfamiliar_{seq}")
            goal = schema._novelty
            assert goal is not None
            assert (goal.observed_kind if mode == "entity" else goal.observed_block.block.block) == f"unfamiliar_{seq}"
            schema.finish_novelty(goal.sequence)
        table = schema._entity_novelty if mode == "entity" else schema._feature_novelty
        assert len(table) == 256
        prior = len(emitted)
        for seq in range(262, 300):
            observed(seq, "unfamiliar_261")
        assert len(emitted) == prior
