"""Isolated audit of LOOK evidence expiry with an ordinary now-visible choice."""
import asyncio
from time import time_ns

import pytest

from relay_v02.decision import CURIOSITY_GOAL
from relay_v02.perception import Frame, State
from relay_v02.storage import create
from test_v02_a2 import until
from test_v02_b1_stop import events
from test_v02_c_walk_runtime import Flat
from test_v02_think_input_recovery import ThinkBackend, choose, opened, options


class IdleWorld(Flat):
    def __init__(self, hunger):
        super().__init__(walk=None, move=False, sheep=True, hunger=hunger)
        self.handlers["REST"] = None
        self.threat = 0

    def publish(self, *, probe=None, look=None):
        self.sequence += 1
        facts = (
            State("BodyHunger", self.hunger), State("BodyHealth", 17),
            State("Inventory", 1, "bread"), State("Inventory", 0, "apple"),
            State("Stationary", 1), State("HandReady", 1), State("NearbyReady", 1),
            State("Threat", self.threat), State("Resting", 0), State("Sleeping", 0),
        )
        self.frames.put_nowait(Frame(
            *self.identity, self.sequence, time_ns() // 1_000_000, facts,
            native_probe=probe, look_focus=self.look if look is None else look, environment_features=(),
        ))
        return self.sequence


@pytest.mark.parametrize("hunger,interruption", [(19, None), (20, None), (19, "death"), (20, "danger")])
def test_expired_look_question_wakes_only_for_previously_hidden_choice(tmp_path, hunger, interruption):
    async def exercise():
        root = tmp_path / "self"
        create(root, "落ち着いて観察する。", [])
        world, backend = IdleWorld(hunger), ThinkBackend()
        stop, worker, session = await opened(root, backend, world, 4096)
        exe = session.execution
        try:
            await until(lambda: len(backend.prompts) == 1)
            assert set(options(backend.prompts[0])) == {"REST", "LOOK"}
            choose(backend, 0, "LOOK")
            await until(lambda: len(backend.prompts) == 2)
            assert set(options(backend.prompts[1])) == {"REST", "QUESTION"}
            assert [r["reason"] for r in events(session, "RUN_ENDED")] == ["OBSERVED_FOCUS"]
            choose(backend, 1)
            await until(lambda: exe.defers == 1)
            if interruption == "death":
                world.sequence += 1
                world.frames.put_nowait(Frame(
                    *world.identity, world.sequence, time_ns() // 1_000_000,
                    (State("BodyHealth", 0),), body_change="DIED",
                ))
                await session.perception.wait_through(world.sequence)
                await asyncio.sleep(.02)
                assert not session.perception.body_available
                assert not exe.cognition.context.presentable()
                assert len(backend.prompts) == 2
                assert [r["reason"] for r in events(session, "RUN_ENDED")] == ["OBSERVED_FOCUS"]
                return
            if interruption == "danger":
                world.threat = 1
                await session.perception.wait_through(world.publish())
                await asyncio.sleep(.02)
                assert exe.capability.curiosity_question() is None
                assert not exe.cognition.context.presentable()
                assert len(backend.prompts) == 2
                return
            # No facts change. Only the original LOOK opening's 64-sample TTL expires.
            sample = exe.capability.goals[CURIOSITY_GOAL].observed_look.sequence
            while session.perception.sequence < sample + 64:
                await session.perception.wait_through(world.publish())
            assert exe.capability.curiosity_question() is not None
            assert len(backend.prompts) == 2
            await session.perception.wait_through(world.publish())
            assert session.perception.sequence == sample + 65
            assert exe.capability.curiosity_question() is None
            presentable = {c.skill.skill_id for c in exe.cognition.context.presentable()}
            assert presentable == ({"EAT", "REST"} if hunger == 19 else {"REST"})
            if hunger == 19:
                await until(lambda: len(backend.prompts) == 3)
                assert set(options(backend.prompts[2])) == {"EAT", "REST"}
                choose(backend, 2)
                await until(lambda: exe.defers == 2)
            for _ in range(20):
                await session.perception.wait_through(world.publish())
            await asyncio.sleep(.02)
            assert len(backend.prompts) == (3 if hunger == 19 else 2)
            assert [r["reason"] for r in events(session, "RUN_ENDED")] == ["OBSERVED_FOCUS"]
        finally:
            for i, request in enumerate(backend.requests):
                if not request.reply.done():
                    choose(backend, i)
                if not request.proof.done():
                    request.proof.set_result(True)
            stop.set()
            await asyncio.wait_for(worker, 2)

    asyncio.run(exercise())
