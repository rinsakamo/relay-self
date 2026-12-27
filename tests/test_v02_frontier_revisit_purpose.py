"""Same-scope successful routes remain ordinary choices; actual no-progress review is distinct."""

import asyncio
from dataclasses import replace
from math import floor
from time import time_ns

from relay_v02.area_exploration import AREA_GOAL
from relay_v02.decision import HUNGER_GOAL, REVIEW_MOVE_GOAL
from relay_v02.observations import EnvironmentFeature, ObservedBlock, ObservedObjects
from relay_v02.perception import Frame, State
from relay_v02.plugins import FrontierMoveReceipt
from relay_v02.storage import create
from relay_v02.walk import WALK_STRENGTH, WalkView, frontier_target
from test_v02_a2 import until
from test_v02_b1_stop import events, started
from test_v02_c_walk_runtime import Trace
from test_v02_food_search_feedback import FoodWorld


class RevisitWorld(FoodWorld):
    def _walk(self):
        direction = 1. if self.z == 0 else -1.
        return WalkView("forward" if direction > 0 else "back",
                        origin_xz=(0., self.z), direction_xz=(0., direction))

    def publish(self, *, probe=None, look=None, arrival=None):
        self.sequence += 1
        states = (
            State("BodyHealth", 20), State("BodyHunger", 10),
            State("Inventory", self.bread, "bread"), State("Inventory", 0, "apple"),
            State("HandReady", 1), State("NearbyReady", 1), State("Threat", 0),
            State("Stationary", 1), State("PositionX", 0), State("PositionY", 64),
            State("PositionZ", floor(self.z)), State("StepTarget", self.source),
            State("StepOpen", 1 if self.source else None), State("AtStep", 0 if self.source else None),
            State("BodyBusy", 0, "EAT"),
        )
        objects = ObservedObjects("minecraft:overworld", 1, (ObservedBlock(1, 64, floor(self.z), "chest"),), ())
        self.frames.put_nowait(Frame(
            *self.identity, self.sequence, time_ns() // 1_000_000, states,
            native_probe=probe, environment_features=self.feature, walk=self.walk,
            observed_objects=objects, frontier_arrival=arrival,
        ))
        return self.sequence

    async def operate(self, operation, target, ref):
        assert operation == "MOVE" and target == frontier_target(self.source)
        self.operations.append((operation, target))
        self.z += 16 * self.walk.direction_xz[1]
        self.source = self.walk = None
        seq = self.publish(probe=f"{ref.request_id}:part:0:next", arrival=(target, (0., 64., self.z)))
        return FrontierMoveReceipt(ref, seq, "DESTINATION_ARRIVED", target,
                                   self.native_session, outcome="SUCCESS", segments=1,
                                   forward=16., horizontal_distance=16.)


class ReviewTrace(Trace):
    def begin_question(self, *_args, **_kwargs):
        # Choose MOVE or explicitly DEFER in this control; real L2 is tested
        # in the independent integrated simulation.
        raise AssertionError("test never chooses a question")


def test_successful_revisit_is_not_physical_denial_then_same_motive_is_reviewed(tmp_path):
    async def exercise():
        root = tmp_path / "self"
        create(root, "食料を探す。", [])
        model, body = ReviewTrace(choose="MOVE"), RevisitWorld()
        stop, worker, session = await started(root, model, body, explore_regions=True)
        try:
            await until(lambda: len(events(session, "RUN_ENDED")) == 1)
            cap = session.execution.capability
            for count in range(2, 7):
                await session.perception.wait_through(body.update())
                await until(lambda: len(events(session, "RUN_ENDED")) == count)
            assert len(body.operations) == 6
            assert all(e["outcome"] == "SUCCESS" and e["reason"] == "DESTINATION_ARRIVED"
                       for e in events(session, "RUN_ENDED"))
            assert any(row.get("exploration_move", {}).get("known_direction") is True
                       and row["goal_id"] == HUNGER_GOAL for menu in model.prompts
                       for row in menu.values() if isinstance(row, dict))
            # Both known routes were genuinely tried with the same unresolved
            # shortage. A return route is still a physical candidate,
            # with its repeated hunger-search tactic ranked lower.
            model.choose = None
            await session.perception.wait_through(body.update())
            await until(lambda: bool(cap.goals.get(REVIEW_MOVE_GOAL)))
            route = next(c for c in cap.candidates(goal_limit=None) if c.frontier)
            assert route.goal_id == HUNGER_GOAL and route.frontier_revisit
            assert cap.frontier_search_exhausted(route)
            assert not cap.frontier_search_exhausted(replace(route, goal_id=AREA_GOAL))
            present = tuple(c for c in session.execution.cognition.context.presentable() if c.frontier)
            assert present and route.frontier_reviewed
            assert all(c.skill.profile == "DIRECT" and c.score == WALK_STRENGTH * .5 for c in present)
            assert all(c.view()["exploration_move"] == {
                "direction": c.frontier.control, "known_direction": True, "max_blocks": 16,
                "route_ahead": "UNKNOWN", "previous_search_no_progress": True,
            } for c in present)
            assert cap.goals[REVIEW_MOVE_GOAL].review.search_stalled
            assert HUNGER_GOAL in cap.goals
            await until(lambda: session.execution.defers > 0)
            # Allow the already-pending completion and renewed grant to drain,
            # then verify no further identical observations reopen cognition.
            for _ in range(6):
                await session.perception.wait_through(body.update())
            assert session.execution.defers <= 2
            before = session.execution.defers
            for _ in range(12):
                await session.perception.wait_through(body.update())
            assert session.execution.defers == before and len(body.operations) == 6
            # Actual revocation is still unavailable. A newly observed grant
            # of the same low-priority tactic may be deliberately selected.
            await session.perception.wait_through(body.update(step=False))
            assert not any(c.frontier for c in session.execution.cognition.context.presentable())
            prompt_count = len(model.prompts)
            model.choose = "MOVE"
            await session.perception.wait_through(body.update())
            await until(lambda: len(events(session, "RUN_ENDED")) == 7)
            assert len(body.operations) == 7 and events(session, "RUN_ENDED")[-1]["outcome"] == "SUCCESS"
            assert any(row.get("exploration_move", {}).get("previous_search_no_progress")
                       for menu in model.prompts[prompt_count:] for row in menu.values()
                       if isinstance(row, dict))
            model.choose = None
            # Materially changed evidence (not a fresh token/clock) makes
            # the same geometry a different search strategy.
            body.feature = (EnvironmentFeature("height_change", "front", 2),)
            await session.perception.wait_through(body.update())
            await until(lambda: any(c.frontier for c in session.execution.cognition.context.presentable()))
            assert not cap.frontier_search_exhausted(
                next(c for c in cap.candidates(goal_limit=None) if c.frontier))
        finally:
            stop.set()
            await asyncio.wait_for(worker, 3)
    asyncio.run(exercise())


def test_positive_matched_terminal_is_not_erased_by_newer_empty_observation():
    from types import SimpleNamespace

    from relay_v02.area_exploration import FrontierAttempt
    from relay_v02.decision import Candidate, Capability, Skill
    from relay_v02.execution import Result
    from relay_v02.failure_review import FailureReview, Strategy
    from relay_v02.plugins import Ref

    scope = ("self", "session", 0, ("world", 1))
    route = FrontierAttempt(("self", "session", 0, "world", 1), (0, 64, 0), (0, 1000),
                            "forward", ())
    strategy = Strategy(*scope, HUNGER_GOAL, "MOVE",
                        ("frontier", 0, 64, 0, 0, 1000, "evidence", 20))
    cap = SimpleNamespace(
        perception=SimpleNamespace(self_id="self", session_id="session"),
        motive_scope=lambda: scope, frontier_strategy=lambda _: strategy,
        goals={HUNGER_GOAL: True}, memory=SimpleNamespace(
            classify=lambda name: "FoodSource" if name == "pig" else "Unknown"),
        failure_review=FailureReview(), replace=lambda goal: cap.goals.update({goal.goal_id: goal}),
    )
    cap.classify_entity = lambda kind: Capability.classify_entity(cap, kind)
    cap.frontier_terminal = lambda result: Capability.frontier_terminal(cap, result)
    def completed(seq, *, terminal_food=False, latest_food=False, exact=True):
        candidate = Candidate(Skill("MOVE", "MOVE", "StepOpen", frontier_target(seq)), HUNGER_GOAL, .06,
                              frontier=route, frontier_revisit=True)
        def frame(number, food, probe):
            return Frame("self", "session", number, number*10, (State("NearbyReady", 1),),
                         native_probe=probe, observed_entity_kinds=("pig",) if food else ())
        terminal = frame(seq+1, terminal_food, "req:part:0:next")
        cap.perception.body_frame = frame(seq+2, latest_food, None)
        cap.perception.body_sequence = seq+2
        result = Result(
            Ref("self", "session", f"run{seq}", f"request{seq}"), "SUCCESS", "DESTINATION_ARRIVED", seq,
            {"frontier": candidate.skill.target, "after": seq+1, "segments": 1, "native_session": "cpu"},
            settled_frame=terminal if exact else None,
        )
        Capability.completed_move(cap, strategy, result, candidate=candidate)

    completed(1, terminal_food=True)
    completed(4, terminal_food=True)
    assert REVIEW_MOVE_GOAL not in cap.goals
    completed(7, latest_food=True)
    completed(10, exact=False)
    assert REVIEW_MOVE_GOAL not in cap.goals
    completed(13)
    assert REVIEW_MOVE_GOAL not in cap.goals
    completed(16)
    assert cap.goals[REVIEW_MOVE_GOAL].review.search_stalled
