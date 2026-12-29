"""Ordinary Runtime exploration continues through a retained observation footprint."""

import asyncio
import json
from math import floor
from time import time_ns

from relay_v02.area_exploration import AREA_GOAL, AREA_STRENGTH
from relay_v02.decision import HUNGER_GOAL
from relay_v02.observations import ObservedBlock, ObservedObjects
from relay_v02.perception import Frame, State
from relay_v02.plugins import FrontierMoveReceipt
from relay_v02.storage import create
from relay_v02.walk import (
    FRONTIER_DISTANCE,
    WALK_STRENGTH,
    FrontierDirection,
    WalkView,
    frontier_control,
    frontier_target,
)
from test_v02_a2 import until
from test_v02_b1_stop import events, started
from test_v02_c_walk_runtime import Trace
from test_v02_frontier_goal import FrontierWorld

DIRECTIONS = {
    "forward": (0., 1.),
    "left": (1., 0.),
    "back": (0., -1.),
    "right": (-1., 0.),
}


class KnownCarpet(FrontierWorld):
    def __init__(self):
        self.x = 0.5
        self.directions = ()
        super().__init__(step=False, z=0.5)

    def navigate(self, x, z, *, directions=()):
        self.x, self.z = x + .5, z + .5
        return self.offer_directions(directions)

    def offer_directions(self, directions):
        self.directions = directions
        self.source = self.sequence + 1 if directions else None
        self.walk = (WalkView("forward", origin_xz=(self.x, self.z),
                              direction_xz=(0., 1.), route_only=True,
                              frontiers=tuple(FrontierDirection(d, DIRECTIONS[d]) for d in directions),
                              frontiers_checked=True) if directions else None)
        return self.publish()

    def publish(self, *, probe=None, look=None, arrival=None):
        self.sequence += 1
        states = (
            State("BodyHealth", 20), State("BodyHunger", self.hunger),
            State("Inventory", 1, "bread"), State("Inventory", 0, "apple"),
            State("HandReady", 1), State("NearbyReady", 1), State("Threat", 0),
            State("Stationary", 1), State("PositionX", floor(self.x)),
            State("PositionY", 64), State("PositionZ", floor(self.z)),
            State("StepTarget", self.source), State("StepOpen", 1 if self.source else None),
            State("AtStep", 0 if self.source else None),
        )
        self.frames.put_nowait(Frame(
            *self.identity, self.sequence, time_ns() // 1_000_000, states,
            native_probe=probe, environment_features=(), walk=self.walk,
            observed_objects=ObservedObjects("minecraft:overworld", 1,
                                             (ObservedBlock(floor(self.x), 63, floor(self.z), "stone"),), ()),
            frontier_arrival=arrival,
        ))
        return self.sequence

    async def operate(self, operation, target, ref):
        control = frontier_control(target)
        assert operation == "MOVE" and control in self.directions
        assert target == frontier_target(self.source, control)
        self.operations.append((operation, target))
        dx, dz = DIRECTIONS[control]
        self.x += FRONTIER_DISTANCE * dx
        self.z += FRONTIER_DISTANCE * dz
        self.directions = ()
        self.source = self.walk = None
        seq = self.publish(probe=f"{ref.request_id}:part:0:next",
                           arrival=(target, (self.x, 64., self.z)))
        return FrontierMoveReceipt(ref, seq, "DESTINATION_ARRIVED", target,
                                   self.native_session, outcome="SUCCESS", segments=1,
                                   forward=16., horizontal_distance=16.)


async def through(session, sequence):
    await asyncio.wait_for(session.perception.wait_through(sequence), 2)


async def seed_carpet(session, body):
    # Previously observed region extends farther toward -X than +X. Feed
    # actual Perception frames, not manufactured coverage-set entries. No
    # physical MOVE grant on those test observations, hence no act or SELECT.
    for x in range(-48, 17, 8):
        for z in range(-48, 49, 8):
            await through(session, body.navigate(x, z))
    await through(session, body.navigate(0, 0))
    cap = session.execution.capability
    assert cap.frontier and cap.idle_view is None
    assert all(not cap.area._unknown((0, 64, 0), heading)
               for heading in ((1000, 0), (-1000, 0), (0, 1000), (0, -1000)))
    return cap


def move_rows(options):
    return {row["exploration_move"]["direction"]: row for row in options.values()
            if isinstance(row, dict) and row["goal_id"] == AREA_GOAL
            and "exploration_move" in row}


def test_known_carpet_keeps_goal_without_grant_and_all_eligible_routes(tmp_path):
    async def exercise():
        root = tmp_path / "self"
        create(root, "未知の場所を少しずつ確かめる。", [])
        model, body = Trace(), KnownCarpet()
        stop, worker, session = await started(root, model, body, explore_regions=True)
        try:
            cap = await seed_carpet(session, body)
            assert AREA_GOAL in cap.goals
            assert cap.area_status == ("NO_CURRENT_ACTION", ())
            assert not model.prompts and not body.operations
            await through(session, body.offer_directions(tuple(DIRECTIONS)))
            await until(lambda: session.execution.defers == 1)

            options = move_rows(model.prompts[-1])
            assert set(options) == set(DIRECTIONS)
            assert options["left"]["score"] == AREA_STRENGTH
            assert all(row["score"] == WALK_STRENGTH for key, row in options.items() if key != "left")
            assert all(row["exploration_move"]["known_direction"] is True
                       and row["exploration_move"]["route_ahead"] == "UNKNOWN"
                       and row["exploration_move"]["max_blocks"] == 16
                       for row in options.values())
            assert "DEFER" in model.prompts[-1].values()
            for _ in range(16):
                await through(session, body.offer_directions(tuple(DIRECTIONS)))
            await asyncio.sleep(0)
            assert len(model.prompts) == 1 and not body.operations

            # The nearest projected direction is no longer physically
            # eligible. It disappears only as an action, not as a motive.
            await through(session, body.offer_directions(()))
            assert AREA_GOAL in cap.goals and not tuple(cap.candidates())
            await through(session, body.offer_directions(("right", "back")))
            await until(lambda: session.execution.defers == 2)
            assert set(move_rows(model.prompts[-1])) == {"right", "back"}

            # Ordinary stronger hunger desire still competes; the inferred
            # boundary does not override its strength or force a MOVE.
            body.hunger = 10
            await through(session, body.offer_directions(tuple(DIRECTIONS)))
            await until(lambda: session.execution.defers == 3)
            eat = next(row for row in model.prompts[-1].values()
                       if isinstance(row, dict) and row["goal_id"] == HUNGER_GOAL)
            assert eat["skill"]["operation"] == "EAT"
            assert eat["score"] > max(row["score"] for row in move_rows(model.prompts[-1]).values())
            assert not body.operations
        finally:
            stop.set()
            await asyncio.wait_for(worker, 4)
    asyncio.run(exercise())


class SelectedDirection(Trace):
    def __init__(self):
        super().__init__()
        self.direction = None

    async def select(self, prompt, identifiers):
        options = json.loads(prompt)["options"]
        self.prompts.append(options)
        assert tuple(options) == identifiers
        return next((key for key, row in options.items()
                     if isinstance(row, dict) and row["goal_id"] == AREA_GOAL
                     and row.get("exploration_move", {}).get("direction") == self.direction),
                    identifiers[-1])


def test_runtime_crosses_known_prefix_then_observes_beyond_boundary(tmp_path):
    async def exercise():
        root = tmp_path / "self"
        create(root, "未知の境界へ安全に進む。", [])
        model, body = SelectedDirection(), KnownCarpet()
        stop, worker, session = await started(root, model, body, explore_regions=True)
        try:
            cap = await seed_carpet(session, body)
            marker = cap.area.coverage_marker
            model.direction = "left"
            await through(session, body.offer_directions(tuple(DIRECTIONS)))
            await until(lambda: len(events(session, "RUN_ENDED")) == 1)
            assert (body.x, body.z) == (16.5, .5)
            assert cap.area.coverage_marker == marker
            assert move_rows(model.prompts[0])["left"]["exploration_move"]["known_direction"]
            assert AREA_GOAL in cap.goals

            # A newly granted direction at the distinct observed destination
            # can be selected again even though the first prefix uncovered
            # no new cells. No automatic continuation without that grant.
            assert len(body.operations) == 1
            await through(session, body.offer_directions(("left",)))
            await until(lambda: len(events(session, "RUN_ENDED")) == 2)
            assert (body.x, body.z) == (32.5, .5)
            assert cap.area.coverage_marker > marker
            assert all(e["outcome"] == "SUCCESS" and e["reason"] == "DESTINATION_ARRIVED"
                       for e in events(session, "RUN_ENDED"))
            assert move_rows(model.prompts[1])["left"]["exploration_move"].get("known_direction") is None
            assert AREA_GOAL in cap.goals
        finally:
            stop.set()
            await asyncio.wait_for(worker, 4)
    asyncio.run(exercise())


def test_local_first_edge_survives_failed_long_frontier_and_source_renewal(tmp_path):
    """Synthetic bounded long-route failure; Body attests only an exact nearby edge."""
    from relay_v02.walk import WalkDestination

    async def exercise():
        root = tmp_path / 'self'
        create(root, 'Explore independently confirmed terrain.', [])
        class TracePrompt(Trace):
            async def select(self, prompt, identifiers):
                if not self.prompts:
                    (tmp_path / 'local-first-edge-prompt.json').write_text(prompt, encoding='utf-8')
                return await super().select(prompt, identifiers)

        model, body = TracePrompt(), KnownCarpet()
        stop, worker, session = await started(root, model, body, explore_regions=True)
        try:
            cap = await seed_carpet(session, body)

            def offer(x=1, z=0):
                body.source = body.sequence + 1
                place = WalkDestination(body.source, x, 64, z, 'nearby', 'step')
                body.walk = WalkView('forward', origin_xz=(body.x, body.z),
                                     direction_xz=(0., 1.), destination=place, route_only=True,
                                     frontiers_checked=True, fixed_destinations=(place,))
                return body.publish()

            await through(session, offer())
            await until(lambda: session.execution.defers == 1)
            choices = [row for row in model.prompts[-1].values()
                       if isinstance(row, dict) and 'local_move' in row]
            assert choices and choices[0]['local_move']['destination'] == [1, 64, 0]
            assert not any('exploration_move' in row for row in choices)
            selected = next(c for c in cap.candidates() if c.local_step is not None)
            await through(session, offer())
            rebound = session.execution.current_move(selected)
            assert rebound is not None and rebound.skill.target != selected.skill.target
            assert rebound.local_step.local_destination == selected.local_step.local_destination
            for _ in range(100):
                await through(session, offer())
            await asyncio.sleep(0)
            assert session.execution.defers == 1 and len(model.prompts) == 1
            assert not body.operations
            await through(session, offer(0, -1))
            await until(lambda: session.execution.defers == 2)
            assert session.execution.current_move(selected) is None
            assert not body.operations
            await through(session, body.offer_directions(()))
            assert AREA_GOAL in cap.goals and not tuple(cap.candidates())
        finally:
            stop.set()
            await asyncio.wait_for(worker, 3)
    asyncio.run(exercise())
