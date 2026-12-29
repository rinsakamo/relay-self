"""A definite unsafe QUESTION must not occupy an ordinary L1 option."""
import asyncio
import json

import pytest

from relay_v02.decision import FOOD_NEED, RESERVE_FOOD_NEED
from relay_v02.perception import State
from relay_v02.storage import create
from test_v02_a2 import until
from test_v02_b1_stop import events, started
from test_v02_derived_goal_runtime import PRODUCTS
from test_v02_reserve_food_need_runtime import NoRouteBody, ReserveBackend


class DangerBody(NoRouteBody):
    def __init__(self, hunger):
        super().__init__(PRODUCTS[0], drops=False)
        self.hunger = hunger
        self.threat = 1

    def states(self):
        return tuple(State("Threat", self.threat) if row.type == "Threat" else row
                     for row in super().states())


@pytest.mark.parametrize("hunger,purpose", [(12, FOOD_NEED), (20, RESERVE_FOOD_NEED)])
def test_danger_never_presents_question_then_calm_reopens_same_need(tmp_path, hunger, purpose):
    async def run():
        root = tmp_path / "self"
        create(root, "食料を慎重に確保したい。", [], world="minecraft")
        body, backend = DangerBody(hunger), ReserveBackend(no_alias=True)
        stop, worker, session = await started(root, backend, body)
        try:
            cap = session.execution.capability
            initial = cap.exploration.target_need(purpose)
            assert initial is not None and not initial.attempted
            # Intermittent inventory readback (same actual stock) cannot make
            # unsafe thinking suddenly eligible or consume the desire.
            for i in range(108):
                body.counts["mutton"] = None if i % 2 == 0 else 0
                await session.perception.wait_through(body.publish())
                await asyncio.sleep(.005)
            await asyncio.sleep(.025)
            assert purpose.goal_id in cap.goals
            assert cap.exploration.target_need(purpose).opening_sequence == initial.opening_sequence
            assert not cap.exploration.target_need(purpose).attempted
            assert not any(c.question_opening is not None for c in cap.candidates(goal_limit=None))
            assert not backend.selects and not backend.questions and not body.calls
            assert not events(session, "RUN_ENDED")
            # The existing ordinary positive-opportunity edge, not a timer,
            # presents the same unconsumed typed need after actual calm.
            body.threat = 0
            await session.perception.wait_through(body.publish())
            await until(lambda: len(events(session, "RUN_ENDED")) == 1)
            row = events(session, "RUN_ENDED")[0]
            assert row["reason"] == "QUESTION_REGISTERED" and row["goal_id"] == purpose.goal_id
            assert len(backend.selects) == len(backend.questions) == 1
            assert backend.questions[0][0].opening_sequence == initial.opening_sequence
            assert cap.exploration.target_need(purpose).attempted
            for _ in range(12):
                await session.perception.wait_through(body.publish())
            assert len(backend.selects) == 1 and not body.calls
        finally:
            stop.set()
            await asyncio.wait_for(worker, 3)
    asyncio.run(run())


def test_same_safe_defer_does_not_consume_or_repeat_question(tmp_path):
    async def run():
        root = tmp_path / "self"
        create(root, "食料を備えたい。", [], world="minecraft")
        class DeferBackend(ReserveBackend):
            async def select(self, prompt, identifiers):
                data = json.loads(prompt)
                self.selects.append(data)
                return next(k for k in identifiers if data["options"][k] == "DEFER")
        body, backend = DangerBody(20), DeferBackend(no_alias=True)
        stop, worker, session = await started(root, backend, body)
        try:
            cap = session.execution.capability
            await asyncio.sleep(.015)
            assert not backend.selects and not events(session, "RUN_ENDED")
            body.threat = 0
            await session.perception.wait_through(body.publish())
            await until(lambda: session.execution.defers == 1)
            assert any(r != "DEFER" and r["skill"]["skill_id"] == "QUESTION" for r in backend.selects[0]["options"].values())
            for _ in range(20):
                await session.perception.wait_through(body.publish())
            await asyncio.sleep(.015)
            assert len(backend.selects) == 1
            assert not cap.exploration.target_need(RESERVE_FOOD_NEED).attempted
            assert cap.question(RESERVE_FOOD_NEED) is not None
            assert not body.calls and not events(session, "RUN_ENDED")
            # An independently observed ingredient now creates a material
            # choice. DEFER was not consumption: the same QUESTION remains
            # a Goal, but its unchanged premise is not the fresh option.
            body.drop_ids = [40]
            await session.perception.wait_through(body.publish())
            await until(lambda: len(backend.selects) == 2)
            rows = [r for r in backend.selects[-1]["options"].values() if r != "DEFER"]
            assert {r["skill"]["skill_id"] for r in rows} == {"PICKUP"}
            assert cap.question(RESERVE_FOOD_NEED) is not None
            assert not cap.exploration.target_need(RESERVE_FOOD_NEED).attempted
            assert not body.calls
        finally:
            stop.set()
            await asyncio.wait_for(worker, 3)
    asyncio.run(run())
