"""CPU-only matched ordinary Runtime exploration across previously observed cells."""

import asyncio
import json
from math import floor
from time import time_ns

import pytest

from relay_v02.area_exploration import AREA_GOAL
from relay_v02.decision import HUNGER_GOAL
from relay_v02.observations import ObservedBlock, ObservedObjects
from relay_v02.perception import Frame, State
from relay_v02.plugins import FrontierMoveReceipt, Receipt
from relay_v02.storage import create
from relay_v02.walk import frontier_target
from test_v02_a2 import until
from test_v02_b1_stop import events, started
from test_v02_c_walk_runtime import Trace
from test_v02_frontier_direction_runtime import DIRECTIONS, IndependentDirections, frontier_rows

CONTROLS = ("forward", "left", "right", "back")


class SurveyedWorld(IndependentDirections):
    """Independent synthetic Body: real observations and qualified mock MOVE receipts."""

    def __init__(self, *, allowed=CONTROLS, blocked=(), hold=False):
        self.allowed = allowed
        self.blocked = set(blocked)
        self.hold = hold
        self.physical_authority_held = False
        super().__init__()
        self.source = self.walk = None
        self.controls = allowed
        self.handler_calls = []
        self.hunger = 20

    def publish(self, *, probe=None, look=None, arrival=None):
        self.sequence += 1
        states = (
            State("BodyHealth", 20), State("BodyHunger", self.hunger),
            State("Inventory", 16, "bread"), State("Inventory", 0, "apple"),
            State("HandReady", 1), State("NearbyReady", self.nearby), State("Threat", self.threat),
            State("Stationary", 1), State("PositionX", floor(self.x)), State("PositionY", 64),
            State("PositionZ", floor(self.z)), State("StepTarget", self.source),
            State("StepOpen", 1 if self.source else None), State("AtStep", 0 if self.source else None),
        )
        self.frames.put_nowait(Frame(
            *self.identity, self.sequence, time_ns() // 1_000_000, states,
            native_probe=probe, environment_features=(), walk=self.walk,
            observed_objects=ObservedObjects("minecraft:overworld", 1, (ObservedBlock(floor(self.x), 63, floor(self.z), "stone"),), ()),
            frontier_arrival=arrival,
        ))
        return self.sequence

    def grant(self, controls=None):
        self.controls = self.allowed if controls is None else controls
        return self.update(step=bool(self.controls))

    async def operate(self, operation, target, ref):
        offered = {frontier_target(self.source, control): control for control in self.controls}
        assert operation == "MOVE" and target in offered
        control = offered[target]
        self.operations.append((operation, target))
        self.handler_calls.append(control)
        if self.hold:
            self.physical_authority_held = True
            return Receipt(ref, None, "HOLD")
        failed = control in self.blocked
        distance = 0. if failed else 16.
        dx, dz = DIRECTIONS[control]
        self.x += dx * distance
        self.z += dz * distance
        self.source = self.walk = None
        terminal = self.publish(probe=f"{ref.request_id}:part:0:next",
                                arrival=None if failed else (target, (self.x, 64., self.z)))
        return FrontierMoveReceipt(
            ref, terminal, "DESTINATION_BLOCKED" if failed else "DESTINATION_ARRIVED",
            target, self.native_session, outcome="FAILED" if failed else "SUCCESS",
            segments=1, forward=distance, horizontal_distance=distance,
        )


class OrdinaryChoices(Trace):
    """Select highest existing exploration score, not a hardcoded heading; otherwise defer."""

    def __init__(self, moves=0):
        super().__init__()
        self.moves = moves
        self.chosen = []
        self.full_prompts = []

    async def select(self, prompt, identifiers):
        decoded = json.loads(prompt)
        self.full_prompts.append(decoded)
        options = decoded["options"]
        self.prompts.append(options)
        assert tuple(options) == identifiers
        frontier = [(key, row) for key, row in options.items()
                    if row != "DEFER" and row.get("goal_id") == AREA_GOAL
                    and "exploration_move" in row]
        if not self.moves or not frontier:
            self.chosen.append("DEFER")
            return identifiers[-1]
        self.moves -= 1
        key, row = max(frontier, key=lambda pair: pair[1]["score"])
        self.chosen.append(row["exploration_move"]["direction"])
        return key


async def survey(session, body):
    # All these are accepted current Body observations through ordinary
    # Runtime; the externally observed synthetic route carries no authority.
    # Retained coverage extends much farther back and sideways than forward.
    for x in range(-64, 65, 8):
        for z in range(-64, 17, 8):
            body.x = float(x)
            await session.perception.wait_through(body.update(step=False, z=float(z)))
    body.x = 0.
    await session.perception.wait_through(body.update(step=False, z=0.))
    cap = session.execution.capability
    assert cap.frontier and cap.idle_view is None and not cap.area._full
    assert all(cap.area._unknown((0, 64, 0), heading) == 0 for heading in (
        (0, 1000), (1000, 0), (-1000, 0), (0, -1000),
    ))
    assert not body.operations
    return cap


def assert_matched_prompt(options, expected):
    rows = frontier_rows(options)
    assert {row["exploration_move"]["direction"] for row in rows} == set(expected)
    assert {row["goal_id"] for row in rows} == {AREA_GOAL}
    assert all(row["exploration_move"]["route_ahead"] == "UNKNOWN" for row in rows)
    assert "DEFER" in options.values()
    return rows


def test_open_frontier_crosses_retained_known_prefix_to_unexamined_footprint(tmp_path):
    async def exercise():
        root = tmp_path / "self"
        create(root, "未知の場所を慎重に確かめたい。", [])
        body, model = SurveyedWorld(), OrdinaryChoices(moves=2)
        stop, worker, session = await started(root, model, body, explore_regions=True)
        try:
            cap = await survey(session, body)
            assert AREA_GOAL in cap.goals
            assert not any(c.frontier for c in cap.candidates(goal_limit=None))
            marker = cap.area.coverage_marker
            await session.perception.wait_through(body.grant())
            await until(lambda: len(events(session, "RUN_ENDED")) == 1)
            rows = assert_matched_prompt(model.prompts[0], CONTROLS)
            assert all(row["exploration_move"].get("known_direction") is True for row in rows)
            assert model.chosen == ["forward"]
            assert (body.x, body.z) == (0., 16.)
            assert cap.area.coverage_marker == marker  # no immediate novel footprint
            assert AREA_GOAL in cap.goals  # known-prefix movement did not exhaust exploration
            await session.perception.wait_through(body.grant())
            await until(lambda: len(events(session, "RUN_ENDED")) == 2)
            assert (body.x, body.z) == (0., 32.)
            assert cap.area.coverage_marker > marker
            assert model.chosen[:2] == ["forward", "forward"]
            assert [row["reason"] for row in events(session, "RUN_ENDED")] == ["DESTINATION_ARRIVED"] * 2
            assert len(body.operations) == 2
            print("MATCHED_OPEN_FRONTIER", json.dumps(model.full_prompts[:2], ensure_ascii=False))
        finally:
            stop.set()
            await asyncio.wait_for(worker, 3)
    asyncio.run(exercise())


@pytest.mark.parametrize("control", CONTROLS)
def test_open_frontier_only_current_independent_grant_survives_and_defer_is_quiet(tmp_path, control):
    async def exercise():
        root = tmp_path / "self"
        create(root, "未知の場所を確かめたい。", [])
        body, model = SurveyedWorld(allowed=(control,)), OrdinaryChoices()
        stop, worker, session = await started(root, model, body, explore_regions=True)
        try:
            cap = await survey(session, body)
            assert AREA_GOAL in cap.goals
            for _ in range(20):
                await session.perception.wait_through(body.grant(()))
            assert not model.prompts and not any(c.frontier for c in cap.candidates(goal_limit=None))
            await session.perception.wait_through(body.grant())
            await until(lambda: session.execution.defers == 1)
            assert_matched_prompt(model.prompts[0], (control,))
            assert model.chosen == ["DEFER"]
            for _ in range(25):
                await session.perception.wait_through(body.grant())
            assert len(model.prompts) == 1 and not body.operations
            # Ordinary current hunger may compete; area remains weak and never forces a move.
            body.hunger = 10
            await session.perception.wait_through(body.grant())
            await until(lambda: session.execution.defers == 2)
            assert AREA_GOAL in cap.goals
            assert any(row != "DEFER" and row["goal_id"] == HUNGER_GOAL
                       for row in model.prompts[-1].values())
            assert_matched_prompt(model.prompts[-1], (control,))
            assert not body.operations
        finally:
            stop.set()
            await asyncio.wait_for(worker, 3)
    asyncio.run(exercise())


@pytest.mark.parametrize("hold", [False, True])
def test_open_frontier_stopped_route_or_authority_hold_never_forces_reissue(tmp_path, hold):
    async def exercise():
        root = tmp_path / "self"
        create(root, "安全な範囲で探索する。", [])
        body, model = SurveyedWorld(allowed=("forward",), blocked=("forward",), hold=hold), OrdinaryChoices(moves=2)
        stop, worker, session = await started(root, model, body, explore_regions=True)
        try:
            cap = await survey(session, body)
            await session.perception.wait_through(body.grant())
            await until(lambda: len(events(session, "RUN_ENDED")) == 1)
            ended = events(session, "RUN_ENDED")[0]
            assert ended["reason"] == ("HOLD" if hold else "DESTINATION_BLOCKED")
            assert AREA_GOAL in cap.goals
            for _ in range(20):
                await session.perception.wait_through(body.grant())
            assert len(body.operations) == 1
            # Fresh grant of a different route, not recovered direction or new authority.
            await session.perception.wait_through(body.grant(("forward", "left")))
            if hold:
                for _ in range(20):
                    await session.perception.wait_through(body.grant(("forward", "left")))
                assert len(body.operations) == 1  # Runtime HOLD remains physical.
            else:
                await until(lambda: len(events(session, "RUN_ENDED")) == 2)
                assert body.handler_calls == ["forward", "left"]
                assert events(session, "RUN_ENDED")[-1]["reason"] == "DESTINATION_ARRIVED"
                assert (body.x, body.z) == (16., 0.)
                assert cap.goals[AREA_GOAL].strength > 0
        finally:
            stop.set()
            await asyncio.wait_for(worker, 3)
    asyncio.run(exercise())
