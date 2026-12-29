"""Joint intent/physical qualification regression with synthetic ordinary Runtime.

This test deliberately supplies no DIG/PICKUP/CRAFT authority. A known unmet
stock goal can motivate already qualified frontier movement, but not manufacture
an object, a write, or an independent duplicate MOVE.
"""

import asyncio
import json
from math import floor
from time import time_ns
from types import SimpleNamespace

import pytest

from relay_v02.area_exploration import AREA_GOAL
from relay_v02.decision import HOME_GOAL, HUNGER_GOAL
from relay_v02.home_knowledge import CurrentHome
from relay_v02.long_goal import LongGoalCondition, LongGoalProposal
from relay_v02.observations import ObservedBlock, ObservedObjects
from relay_v02.perception import Frame, State
from relay_v02.storage import create
from test_v02_a2 import until
from test_v02_b1_stop import events, started
from test_v02_c_walk_runtime import Trace
from test_v02_open_frontier_matched import SurveyedWorld, survey


class JointWorld(SurveyedWorld):
    def __init__(self, *, hold=False, home=False):
        self.stock = 1
        self.home = None
        self.daylight = 1
        super().__init__(allowed=("back" if home else "forward",), hold=hold)

    def publish(self, *, probe=None, look=None, arrival=None):
        self.sequence += 1
        states = (
            State("BodyHealth", 20), State("BodyHunger", self.hunger),
            State("Inventory", 16, "bread"), State("Inventory", 0, "apple"),
            State("Inventory", self.stock, "oak_log"),
            State("HandReady", 1), State("NearbyReady", self.nearby), State("Threat", self.threat),
            State("Stationary", 1), State("Daylight", self.daylight),
            State("PositionX", floor(self.x)), State("PositionY", 64),
            State("PositionZ", floor(self.z)), State("StepTarget", self.source),
            State("StepOpen", 1 if self.source else None), State("AtStep", 0 if self.source else None),
        )
        self.frames.put_nowait(Frame(
            *self.identity, self.sequence, time_ns() // 1_000_000, states,
            native_probe=probe, environment_features=(), walk=self.walk,
            observed_objects=ObservedObjects("minecraft:overworld", 1,
                (ObservedBlock(floor(self.x), 63, floor(self.z), "stone"),), ()),
            frontier_arrival=arrival, current_home=self.home,
        ))
        return self.sequence


class JointBackend(Trace):
    """Ordinary mock model chooses DEFER, or one MOVE if exercising HOLD."""
    def __init__(self, mode):
        super().__init__()
        self.mode = mode
        self.release = asyncio.Event()

    async def select(self, prompt, identifiers):
        options = json.loads(prompt)["options"]
        self.prompts.append(options)
        assert tuple(options) == identifiers
        if self.mode != "defer" and len(self.prompts) == 1:
            await self.release.wait()
            return next((key for key, row in options.items() if row != "DEFER"
                         and row["skill"]["skill_id"] == "MOVE"), identifiers[-1])
        return identifiers[-1]


def motives(candidate):
    return {candidate.goal_id, *candidate.motive_refs}


def frontier_candidates(cap):
    return tuple(c for c in cap.candidates(goal_limit=None) if c.frontier is not None)


@pytest.mark.parametrize("home", [False, True])
@pytest.mark.parametrize("mode", ["defer", "hold", "arrive"])
def test_resource_search_and_area_share_one_physical_move_without_forcing_other_goals(tmp_path, mode, home):
    async def scenario():
        root = tmp_path / "self"
        create(root, "食事と必要な物資と探索をバランスよく考えたい。", [])
        body, backend = JointWorld(hold=mode == "hold", home=home), JointBackend(mode)
        stop, worker, session = await started(root, backend, body, explore_regions=True)
        try:
            cap = await survey(session, body)
            assert AREA_GOAL in cap.goals
            # Accepted condition comes only from the real current long-goal
            # offering, backed by a carried item observation, not a hidden source.
            offered = LongGoalCondition("inventory", "oak_log", 1)
            assert offered in cap.long_goal_options()
            target = LongGoalCondition("inventory", "oak_log", 2)
            source = SimpleNamespace(long_goal_scope=cap.long_goal_scope(),
                                     long_goal_options=(("lg:1", offered),), long_goal_plan_ids=())
            assert cap.offer_long_goal(SimpleNamespace(source=source,
                long_goal=LongGoalProposal("予備の材料を確保したい", (target,))))
            long_key = cap._long_goal_key(target)
            assert long_key in cap.goals
            assert cap.long_goals.view()[0]["state"] == "ACTIVE"
            if home:
                # The Body positively identifies a previously used home in
                # the surveyed region, but has not qualified any current route.
                body.home = CurrentHome("minecraft:overworld", 1, (0, 64, -40))
                body.daylight = 0
            for _ in range(8):
                await session.perception.wait_through(body.grant(()))
            assert not body.operations and not frontier_candidates(cap)
            if home:
                assert HOME_GOAL in cap.goals
            # Only present a positively qualified direction. Hunger provides
            # another ordinary goal without cancelling the resource intention.
            body.hunger = 10
            await session.perception.wait_through(body.grant())
            await until(lambda: bool(backend.prompts))
            rows = frontier_candidates(cap)
            assert len(rows) == 1
            assert {AREA_GOAL, long_key} <= motives(rows[0])
            if home:
                assert HOME_GOAL in motives(rows[0])
            assert rows[0].frontier.control == ("back" if home else "forward")
            assert not cap.area.fresh_move(session.perception.body_frame)
            shown = [row for row in backend.prompts[0].values() if row != "DEFER"]
            assert len([row for row in shown if row["skill"]["skill_id"] == "MOVE"]) == 1
            assert any(row["goal_id"] == HUNGER_GOAL for row in shown)
            assert "DEFER" in backend.prompts[0].values()
            if mode != "defer":
                backend.release.set()
                await until(lambda: bool(events(session, "RUN_ENDED")))
                terminal = events(session, "RUN_ENDED")[0]
                assert terminal["reason"] == ("HOLD" if mode == "hold" else "DESTINATION_ARRIVED")
                assert body.physical_authority_held == (mode == "hold")
                assert len(body.operations) == 1
                if mode == "arrive":
                    # A settled movement through the retained coverage does
                    # not itself supply the missing resource. A fresh grant
                    # from the independently observed new position may open
                    # the next ordinary decision, which here DEFERs.
                    assert body.z == (-16. if home else 16.)
                    assert cap.long_goals.view()[0]["state"] == "ACTIVE"
                    assert body.stock == 1
                    assert not frontier_candidates(cap)
                    await session.perception.wait_through(body.grant())
                    await until(lambda: len(backend.prompts) >= 2 and any(
                        row != "DEFER" and row["skill"]["skill_id"] == "MOVE"
                        for row in backend.prompts[-1].values()))
                    await until(lambda: session.execution.defers == len(backend.prompts) - 1)
            else:
                await until(lambda: session.execution.defers == 1)
                assert not body.operations
            # The arrival may also expose a separate ordinary EAT-only
            # decision before the next MOVE grant. Once those fresh choices
            # have been considered, static repeat grants must be quiescent.
            considered = len(backend.prompts)
            assert 2 <= considered <= 3 if mode == "arrive" else considered == 1
            for _ in range(20):
                await session.perception.wait_through(body.grant())
            assert len(backend.prompts) == considered
            assert len(body.operations) == int(mode != "defer")
            # Observation of sufficient stock is independent from MOVE. It
            # completes the accepted condition; ordinary exploration persists.
            body.stock = 2
            await session.perception.wait_through(body.grant())
            assert cap.long_goals.view()[0]["state"] == "COMPLETED"
            assert long_key not in cap.goals and AREA_GOAL in cap.goals
            if home:
                assert HOME_GOAL in cap.goals
            if mode != "hold":
                assert all(long_key not in motives(row) for row in frontier_candidates(cap))
            assert len(body.operations) == int(mode != "defer")
        finally:
            backend.release.set()
            stop.set()
            await asyncio.wait_for(worker, 3)
    asyncio.run(scenario())
