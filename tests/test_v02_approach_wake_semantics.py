"""Ordinary Runtime wake is distinct from tracking-coordinate freshness."""
import asyncio

import pytest

from relay_v02.storage import create
from test_v02_a2 import until
from test_v02_b1_stop import started
from test_v02_c_walk_runtime import Trace
from test_v02_multi_approaches import TwoKinds


@pytest.mark.parametrize('regional', [True, False])
def test_same_incarnations_move_without_reopening_deferred_select(tmp_path, regional):
    async def scenario():
        root = tmp_path / "self"
        create(root, "生存する。", [], world="minecraft")
        world, model = TwoKinds(), Trace()
        stop, worker, s = await started(root, model, world, explore_regions=regional)
        execution = s.execution
        try:
            await until(lambda: execution.defers == 1)
            old = next(c for c in execution.cognition.context._last_choices
                       if c.skill.target == "subject:7:1")
            for n in range(1, 11):
                world.move = n
                await s.perception.wait_through(world.publish())
                for _ in range(5):
                    await asyncio.sleep(0)
                assert execution.current_move(old).approach.place.cell[2] == 8 + n
                assert len(model.prompts) == 1
                assert not execution.pending.is_set()
            # New incarnation is independently eligible even when primary keeps moving.
            world.pig_birth = world.sequence + 1
            await s.perception.wait_through(world.publish())
            await until(lambda: execution.defers == 2)
            assert len(model.prompts) == 2
            assert any(c.skill.target == f"subject:8:{world.pig_birth}"
                       for c in execution.cognition.context._last_choices)
            # Losing an optional lower-ranked route alone cannot force a new
            # choice. Restoration, when it fits, is a positive opportunity.
            world.food = False
            await s.perception.wait_through(world.publish())
            for _ in range(5):
                await asyncio.sleep(0)
            count = len(model.prompts)
            world.food = True
            await s.perception.wait_through(world.publish())
            await until(lambda: len(model.prompts) > count)
            assert not world.operations
        finally:
            stop.set()
            await asyncio.wait_for(worker, 3)
    asyncio.run(scenario())
