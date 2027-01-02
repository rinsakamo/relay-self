"""Static unknown routes wait for positive new evidence in the ordinary Self loop."""
import asyncio
from dataclasses import replace

import pytest

from relay_v02.perception import State
from relay_v02.plugins import Receipt
from relay_v02.storage import create
from relay_v02.walk import MoveIntentDirection
from test_v02_a2 import until
from test_v02_b1_stop import events, started
from test_v02_c_walk_runtime import Flat, Trace
from test_v02_move_intent_cognition import frame


class UnknownRoutes(Flat):
    supports_frontier_move = True

    def __init__(self, reason, n):
        super().__init__(look=False)
        self.handlers = {"MOVE": None}
        self.directions = tuple(MoveIntentDirection(control, direction, "UNKNOWN", reason, digest * 64)
                                for control, direction, digest in (("forward", (0., 1.), "a"),
                                ("left", (-1., 0.), "b"), ("right", (1., 0.), "c"),
                                ("back", (0., -1.), "d"))[:n])
        self.at = 1_000
        self.reads = []

    def publish(self, **kwargs):
        self.sequence += 1
        row = frame(self.sequence)
        self.frames.put_nowait(replace(row, self_id=self.identity[0], session_id=self.identity[1],
            observed_at=self.at, move_intent_directions=self.directions,
            percepts=row.percepts + (State("BodyHealth", 20), State("BodyHunger", 20),
                                     State("Resting", 0), State("Sleeping", 0))))
        return self.sequence

    async def resolve_move_intent(self, target, ref):
        self.reads.append((target, self.at))
        assert any(row.target == target and row.status == "UNKNOWN" for row in self.directions)
        return Receipt(ref, None, "MOVE_INTENT_" + next(row.reason for row in self.directions if row.target == target))

    async def operate(self, operation, target, ref):
        raise AssertionError("unknown read-only direction must never be dispatched")


@pytest.mark.parametrize("reason,n", [("TERRAIN_UNKNOWN",4),("HEAD_CLEARANCE",2),("NO_ROUTE",1)])
def test_ordinary_runtime_reopens_unknown_on_material_change_not_elapsed_time(tmp_path, reason, n):
    async def scenario():
        world, backend = UnknownRoutes(reason, n), Trace(choose="MOVE")
        root = tmp_path / "self"
        create(root, "探索し、見える事実だけで判断する。", [])
        stop, worker, session = await started(root, backend, world, explore_regions=True)
        try:
            # Spend one selected read per actual unknown binding, never a write.
            await until(lambda: len(world.reads) == n and len(events(session,"RUN_ENDED")) >= n)
            assert len({target for target, _ in world.reads}) == n
            for offset in (10_000, 20_000, 50_000, 59_999, 60_000, 120_000, 600_000):
                world.at = 1_000 + offset
                await session.perception.wait_through(world.publish())
            await asyncio.sleep(.02)
            assert len(world.reads) == n
            assert not session.execution.cognition.context.presentable()

            # Actual changed direction evidence reopens that read immediately.
            world.at += 1
            world.directions = (replace(world.directions[0], evidence_key="e"*64), *world.directions[1:])
            await session.perception.wait_through(world.publish())
            await until(lambda: len(world.reads) == n+1 and len(events(session,"RUN_ENDED")) >= n+1)
            assert all(row["reason"].startswith("MOVE_INTENT_") and row["outcome"] is None
                       for row in events(session,"RUN_ENDED"))
            assert not world.operations

            # Even the changed but still unconfirmed result now waits again.
            world.at += 600_000
            await session.perception.wait_through(world.publish())
            await asyncio.sleep(.02)
            assert len(world.reads) == n+1

            # L1 may DEFER a further genuinely new read-only binding.
            world.directions = (replace(world.directions[0], evidence_key="f"*64), *world.directions[1:])
            backend.choose = None
            await session.perception.wait_through(world.publish())
            await until(lambda: session.execution.defers >= 1)
            number = len(backend.prompts)
            for offset in (1000, 7500, 60_000, 600_000):
                world.at += offset
                await session.perception.wait_through(world.publish())
            await asyncio.sleep(.02)
            assert len(world.reads) == n+1 and len(backend.prompts) == number

            # Positively observed blockage never becomes a timed opportunity.
            world.directions = tuple(replace(row,status="BLOCKED",reason="SUPPORT") for row in world.directions)
            await session.perception.wait_through(world.publish())
            await asyncio.sleep(.02)
            assert len(world.reads) == n+1 and len(backend.prompts) == number
            assert not world.operations
        finally:
            stop.set()
            await asyncio.wait_for(worker,3)
    asyncio.run(scenario())
