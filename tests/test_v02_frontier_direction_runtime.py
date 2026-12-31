"""Runtime recovery after a blocked frontier, using independently issued Body directions."""

import asyncio
import json
from dataclasses import replace
from math import floor, pi
from time import time_ns

from relay_v02.area_exploration import AREA_GOAL
from relay_v02.look import LookView
from relay_v02.observations import ObservedBlock, ObservedObjects
from relay_v02.perception import Frame, State
from relay_v02.plugins import FrontierMoveReceipt
from relay_v02.storage import create
from relay_v02.walk import (
    ApproachSubject,
    FrontierDirection,
    WalkDestination,
    WalkView,
    frontier_target,
    frontier_view,
    valid_walk_view,
)
from test_v02_a2 import until
from test_v02_b1_stop import events, started
from test_v02_c_walk_runtime import Trace
from test_v02_frontier_goal import FrontierWorld

DIRECTIONS = {"forward": (0., 1.), "left": (1., 0.), "right": (-1., 0.), "back": (0., -1.)}


class IndependentDirections(FrontierWorld):
    def __init__(self):
        self.x = 0.
        self.controls = ("forward",)
        self.threat, self.nearby = 0, 1
        super().__init__()

    def _walk(self):
        return WalkView(
            "forward", origin_xz=(self.x, self.z), direction_xz=DIRECTIONS["forward"],
            frontiers=tuple(FrontierDirection(control, DIRECTIONS[control]) for control in self.controls),
        )

    def publish(self, *, probe=None, look=None, arrival=None):
        self.sequence += 1
        states = (
            State("BodyHealth", 20), State("BodyHunger", 20),
            State("Inventory", 1, "bread"), State("Inventory", 0, "apple"),
            State("HandReady", 1), State("NearbyReady", self.nearby), State("Threat", self.threat),
            State("Stationary", 1), State("PositionX", floor(self.x)), State("PositionY", 64),
            State("PositionZ", floor(self.z)), State("StepTarget", self.source),
            State("StepOpen", 1 if self.source else None), State("AtStep", 0 if self.source else None),
        )
        # The same level is observed before and after the stop. Chest evidence
        # identifies a scope only; it does not confer a route or goal.
        objects = ObservedObjects(
            "minecraft:overworld", 1, (ObservedBlock(1, 64, floor(self.z), "chest"),), (),
        )
        self.frames.put_nowait(Frame(
            *self.identity, self.sequence, time_ns() // 1_000_000, states,
            native_probe=probe, environment_features=(), walk=self.walk,
            observed_objects=objects, frontier_arrival=arrival,
        ))
        return self.sequence

    async def operate(self, operation, target, ref):
        offered = {frontier_target(self.source, c): c for c in self.controls}
        assert operation == "MOVE" and target in offered
        control = offered[target]
        self.operations.append((operation, target))
        dx, dz = DIRECTIONS[control]
        first = len(self.operations) == 1
        if first:
            assert control == "forward"
        else:
            assert control in {"left", "right"}
        distance = 3.5 if first else 16.
        self.x += dx * distance
        self.z += dz * distance
        self.source = self.walk = None
        terminal = self.publish(
            probe=f"{ref.request_id}:part:0:next",
            arrival=None if first else (target, (self.x, 64., self.z)),
        )
        return FrontierMoveReceipt(
            ref, terminal, "DESTINATION_BLOCKED" if first else "DESTINATION_ARRIVED",
            target, self.native_session, outcome="FAILED" if first else "SUCCESS",
            segments=1, forward=distance, horizontal_distance=distance,
        )


class ChooseDirection(Trace):
    hold_risk = False

    async def select(self, prompt, identifiers):
        options = json.loads(prompt)["options"]
        self.prompts.append(options)
        assert tuple(options) == identifiers
        if self.hold_risk:
            return identifiers[-1]
        desired = {"forward"} if len(self.prompts) == 1 else {"left", "right"}
        return next(
            (key for key, row in options.items()
             if row != "DEFER" and row.get("exploration_move", {}).get("direction") in desired),
            identifiers[-1],
        )


def frontier_rows(menu):
    return [row for row in menu.values()
            if row != "DEFER" and "exploration_move" in row]


def test_blocked_forward_admits_only_independent_safe_lateral_directions(tmp_path):
    async def exercise():
        root = tmp_path / "self"
        create(root, "周囲を慎重に確かめたい。", [])
        body, model = IndependentDirections(), ChooseDirection()
        stop, worker, session = await started(root, model, body, explore_regions=True)
        try:
            await until(lambda: len(events(session, "RUN_ENDED")) == 1)
            first, = events(session, "RUN_ENDED")
            assert first["target"] == "frontier:1:forward:16"
            assert first["reason"] == "DESTINATION_BLOCKED" and body.z == 3.5
            assert first["native_evidence"]["progress_blocks"] == 3.5
            for _ in range(20):
                await session.perception.wait_through(body.update())
            cap = session.execution.capability
            assert AREA_GOAL in cap.goals and not any(c.frontier for c in cap.candidates(goal_limit=None))
            assert len(model.prompts) == 1 and len(body.operations) == 1

            body.controls = ("forward", "left", "right")
            # An independently admitted route remains an option in danger,
            # not a safety assertion. The L1 proxy deliberately defers it.
            model.hold_risk = True
            body.threat = 1
            await session.perception.wait_through(body.update())
            retained = tuple(c for c in cap.candidates(goal_limit=None) if c.frontier)
            assert retained and {c.frontier.control for c in retained} <= {"left", "right"}
            await until(lambda: len(model.prompts) >= 2 and session.execution.cognition.phase == "IDLE")
            assert len(body.operations) == 1
            # Unknown nearby scope: the current provider withdraws its grants.
            body.threat, body.nearby = 0, 0
            await session.perception.wait_through(body.update(step=False))
            assert not any(c.frontier for c in cap.candidates(goal_limit=None))
            assert len(body.operations) == 1
            model.hold_risk = False
            body.nearby = 1
            await session.perception.wait_through(body.update())
            await until(lambda: len(events(session, "RUN_ENDED")) == 2)
            second = events(session, "RUN_ENDED")[1]
            alternatives = next(rows for menu in reversed(model.prompts[1:]) if (rows := frontier_rows(menu)))
            assert alternatives
            assert {row["exploration_move"]["direction"] for row in alternatives} <= {"left", "right"}
            assert all(row["skill"]["target"].split(":")[2] == row["exploration_move"]["direction"]
                       for row in alternatives)
            chosen = next(row for row in alternatives if row["skill"]["target"] == second["target"])
            direction = chosen["exploration_move"]["direction"]
            assert second["reason"] == "DESTINATION_ARRIVED"
            assert second["native_evidence"]["progress_blocks"] == 16.
            assert body.x == (16. if direction == "left" else -16.) and body.z == 3.5
            assert len(body.operations) == 2 and body.walk is None
            assert not any(c.frontier for c in cap.candidates(goal_limit=None))
        finally:
            stop.set()
            await asyncio.wait_for(worker, 3)
    asyncio.run(exercise())


def test_independent_authority_is_not_fabricated_from_fixed_subject_or_look():
    # The primary adaptive route and its old token cannot be aliased into
    # another direction. A supplied independent left certificate is distinct.
    for place in (
        WalkDestination(3, 0, 64, 5, "nearby", "chest"),
        WalkDestination(3, 0, 64, 5, "nearby", "sheep", ApproachSubject(11, 2)),
    ):
        base = WalkView("forward", "nearby", place.kind, origin_xz=(0., 0.),
                        direction_xz=(0., 1.), destination=place, route_only=True)
        assert valid_walk_view(base)
        assert frontier_view(base, 3, frontier_target(3)) is None
        assert frontier_view(base, 3, frontier_target(3, "left")) is None
        explicit = replace(base, frontiers=(FrontierDirection("left", (1., 0.)),))
        selected = frontier_view(explicit, 3, frontier_target(3, "left"))
        assert selected is not None and selected.destination is None
        assert selected.direction_xz == (1., 0.)
        assert frontier_view(explicit, 3, frontier_target(2, "left")) is None
        assert frontier_view(explicit, 3, frontier_target(3, "forward")) is None
        assert frontier_view(explicit, 3, frontier_target(3)) is None
        wrong = replace(base, frontiers=(FrontierDirection("left", (0., 1.)),))
        assert not valid_walk_view(wrong)
    # A valid LOOK may exist alone but is not a frontier route authorization.
    assert LookView("minecraft:overworld", 1, pi, (0,64,0)).origin == (0,64,0)
    assert frontier_view(None, 3, frontier_target(3, "left")) is None


def test_checked_empty_direction_set_does_not_infer_legacy_route():
    legacy = WalkView("forward", origin_xz=(0., 0.), direction_xz=(0., 1.))
    assert frontier_view(legacy, 3, frontier_target(3)) is legacy
    checked = replace(legacy, frontiers_checked=True)
    assert valid_walk_view(checked)
    assert frontier_view(checked, 3, frontier_target(3)) is None
    assert frontier_view(checked, 3, frontier_target(3, "forward")) is None
