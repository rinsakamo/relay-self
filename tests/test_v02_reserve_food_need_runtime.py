"""A reserve shortage remains a distinct ordinary QUESTION without a walk grant."""
import asyncio
import json

import pytest

from relay_v02.decision import RESERVE_FOOD_NEED
from relay_v02.perception import State
from relay_v02.storage import create
from relay_v02.survival import FOOD_RESERVE_GOAL, HUNGER_GOAL
from test_v02_a2 import until
from test_v02_b1_stop import events, started
from test_v02_derived_goal_runtime import PRODUCTS, Backend, Body, requirement_goals


class NoRouteBody(Body):
    def states(self):
        return super().states() + (State("StepOpen", 0),)


def is_requirement(row):
    return any(goal.startswith("acquisition:REQUIRE:")
               for goal in (row["goal_id"], *row.get("motive_refs", ())))


class ReserveBackend(Backend):
    async def select(self, prompt, identifiers):
        options = json.loads(prompt)["options"]
        for key in identifiers:
            row = options[key]
            if isinstance(row, dict) and row["skill"]["skill_id"] == "QUESTION":
                self.selects.append(json.loads(prompt))
                return key
        for key in identifiers:
            row = options[key]
            if isinstance(row, dict) and row["skill"]["skill_id"] == "PICKUP" and is_requirement(row):
                # One physical pickup carries the ordinary strongest motive and
                # the independently valid prerequisite as an alias. Choose the
                # same physical action without requiring duplicate L1 entries.
                self.selects.append(json.loads(prompt))
                self.derivations.append(row)
                return key
        return await super().select(prompt, identifiers)


@pytest.mark.parametrize("count", [0, 1, 3])
def test_no_walk_reserve_question_once_and_no_physical_action(tmp_path, count):
    async def run():
        root = tmp_path / "self"
        create(root, "空腹になる前にも食べ物を用意したい。", [], world="minecraft")
        body = NoRouteBody(PRODUCTS[0], drops=False)
        body.hunger = 20
        body.counts["bread"] = count
        # MOVE is supported, but Body supplies no walk/StepOpen grant.
        body.handlers["MOVE"] = None
        backend = ReserveBackend(no_alias=True)
        stop, worker, session = await started(root, backend, body)
        try:
            await until(lambda: len(events(session, "RUN_ENDED")) == 1)
            cap = session.execution.capability
            source, prompt, _ = backend.questions[0]
            assert source.goal_id == FOOD_RESERVE_GOAL and source.missing_target == RESERVE_FOOD_NEED
            assert prompt["missing_target"] == {"goal_id": FOOD_RESERVE_GOAL, "target_type": "Food", "minimum": 4}
            assert prompt["observed_food_count"] == count
            assert prompt["next_goal_options"]["req:1"]["requires"] == {"item": "wheat", "at_least": 3}
            assert HUNGER_GOAL not in cap.goals
            assert events(session, "RUN_ENDED")[0]["reason"] == "QUESTION_REGISTERED"
            assert cap.exploration.target_need(RESERVE_FOOD_NEED).attempted
            for _ in range(1072 if count == 0 else 16):
                await session.perception.wait_through(body.publish())
            await asyncio.sleep(.02)
            assert len(backend.questions) == 1 and not body.calls
            assert not list(cap.candidates(goal_limit=None))
            # An unread count is not a renewed need.
            body.counts["mutton"] = None
            await session.perception.wait_through(body.publish())
            assert FOOD_RESERVE_GOAL in cap.goals
            body.counts["mutton"] = 0
            await session.perception.wait_through(body.publish())
            await asyncio.sleep(.02)
            assert len(backend.questions) == 1
            # Confirmed fulfilment ends the episode. New actual shortage can
            # open it again; no timer or regranted sequence is used.
            body.counts["bread"] = 4
            await session.perception.wait_through(body.publish())
            assert FOOD_RESERVE_GOAL not in cap.goals
            body.counts["bread"] = 2
            await session.perception.wait_through(body.publish())
            await until(lambda: len(events(session, "RUN_ENDED")) == 2)
            assert backend.questions[-1][1]["observed_food_count"] == 2
            assert not body.calls
        finally:
            stop.set()
            await asyncio.wait_for(worker, 3)
    asyncio.run(run())


def test_reserve_L2_current_prerequisite_normal_selection_and_accounting(tmp_path):
    async def run():
        root = tmp_path / "self"
        create(root, "食料を後に備える。", [], world="minecraft")
        body = Body(PRODUCTS[0])
        body.hunger = 20
        body.counts["bread"] = 2
        backend = ReserveBackend()
        stop, worker, session = await started(root, backend, body)
        try:
            await until(lambda: any(e.get("next_goal_status") == "OFFERED" for e in events(session, "RUN_ENDED")))
            await until(lambda: body.counts["wheat"] == 3)
            await until(lambda: not requirement_goals(session))
            assert all(op == "ACQUIRE" for op, _ in body.calls)
            assert len(body.calls) == 2
            assert len(backend.derivations) == 2
            assert all(is_requirement(x) for x in backend.derivations)
            assert body.counts["bread"] == 2 and body.hunger == 20
            assert backend.questions[0][0].goal_id == FOOD_RESERVE_GOAL
        finally:
            stop.set()
            await asyncio.wait_for(worker, 3)
    asyncio.run(run())


def test_unknown_reserve_count_no_question_and_late_fulfilment_is_historical(tmp_path):
    async def run():
        root = tmp_path / "self"
        create(root, "食料を備える。", [], world="minecraft")
        body = NoRouteBody(PRODUCTS[0], drops=False)
        body.hunger = 20
        body.counts["mutton"] = None
        backend = ReserveBackend(hold=True)
        stop, worker, session = await started(root, backend, body)
        try:
            await asyncio.sleep(.03)
            assert not backend.questions
            body.counts["mutton"] = 0
            await session.perception.wait_through(body.publish())
            await asyncio.wait_for(backend.first_dispatched.wait(), 2)
            body.counts["bread"] = 4
            await session.perception.wait_through(body.publish())
            backend.release.set()
            await until(lambda: len(events(session, "RUN_ENDED")) == 1)
            row = events(session, "RUN_ENDED")[0]
            assert row["reason"] == "QUESTION_HISTORICAL"
            assert not requirement_goals(session) and not body.calls
            note = session.memory.inspect(row["question_id"])["payload"]
            assert note["observation"]["historical_context"] == "NEED_CHANGED"
            assert note["observation"]["missing_target"]["minimum"] == 4
            assert "proposed_next_goal" not in note["observation"]
        finally:
            backend.release.set()
            stop.set()
            await asyncio.wait_for(worker, 3)
    asyncio.run(run())


def test_existing_frontier_offer_bound_to_reserve_not_hunger(tmp_path):
    from dataclasses import replace

    from relay_v02.classification_profiles import minecraft_food_profile
    from relay_v02.observations import ObservedDrop, ObservedObjects
    from test_v02_c_walk_runtime import Trace
    from test_v02_frontier_goal import FrontierWorld

    class ReserveFrontier(FrontierWorld):
        def __init__(self):
            super().__init__()
            self.handlers["ACQUIRE"] = None

        async def observe(self):
            frame = await super().observe()
            stock = tuple(State("Inventory", 0, name) for name in minecraft_food_profile()["edible"]
                          if name not in {"bread", "apple"})
            return replace(frame, percepts=frame.percepts + stock,
                           observed_objects=ObservedObjects("minecraft:overworld", 1, (), (ObservedDrop(999, 1, "stick"),)))

    async def run():
        root = tmp_path / "self"
        create(root, "食料を備えるため周囲を探したい。", [], world="minecraft")
        body, backend = ReserveFrontier(), Trace()
        stop, worker, session = await started(root, backend, body, explore_regions=True)
        try:
            await until(lambda: session.execution.defers == 1)
            rows = [r for r in backend.prompts[0].values() if r != "DEFER"]
            frontier, = [r for r in rows if r.get("exploration_move")]
            assert frontier["goal_id"] == FOOD_RESERVE_GOAL
            assert frontier["exploration_move"]["route_ahead"] == "UNKNOWN"
            assert HUNGER_GOAL not in session.execution.capability.goals
            assert not body.operations
            for _ in range(8):
                await session.perception.wait_through(body.update())
            assert len(backend.prompts) == 1
        finally:
            stop.set()
            await asyncio.wait_for(worker, 3)
    asyncio.run(run())


def test_reserve_recall_distinct_from_hunger_and_new_scope_requalifies(tmp_path):
    from relay_v02.decision import FOOD_NEED
    from test_v02_c2_question import QuestionBackend

    async def run():
        root = tmp_path / "self"
        create(root, "食料不足を慎重に考える。", [], world="minecraft")
        body = NoRouteBody(PRODUCTS[0], drops=False)
        body.hunger = 20
        backend = QuestionBackend()
        stop, worker, session = await started(root, backend, body)
        try:
            await until(lambda: len(events(session, "RUN_ENDED")) == 1)
            assert not session.memory.retrieve_questions(
                {"missing_target": FOOD_NEED.view()}, self_id=session.perception.self_id)
            known = session.memory.retrieve_questions(
                {"missing_target": RESERVE_FOOD_NEED.view()}, self_id=session.perception.self_id)
            assert len(known) == 1 and known[0]["status"] == "UNTESTED"
            # Unknown observation does not renew the old attempt, but a
            # positively different native epoch starts a distinct need.
            body.scope = ("minecraft:overworld", 2)
            await session.perception.wait_through(body.publish())
            await until(lambda: len(events(session, "RUN_ENDED")) == 2)
            data = json.loads(backend.requests[-1]["messages"][1]["content"])
            assert data["observed_food_count"] == 0
            assert data["retrieved_hypotheses"] == list(known)
            assert not body.calls
        finally:
            stop.set()
            await asyncio.wait_for(worker, 3)
    asyncio.run(run())
