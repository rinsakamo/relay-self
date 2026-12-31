"""Independent purposes share one ordinary physical choice."""

import asyncio
from dataclasses import replace
from math import pi

import pytest

from relay_v02.area_exploration import AREA_GOAL
from relay_v02.classification_profiles import minecraft_food_profile
from relay_v02.decision import Candidate, Skill, aggregate_candidates
from relay_v02.look import LookView
from relay_v02.observations import ObservedDrop, ObservedObjects
from relay_v02.perception import State
from relay_v02.storage import create
from relay_v02.survival import FOOD_RESERVE_GOAL, HUNGER_GOAL
from test_v02_a2 import until
from test_v02_b1_stop import started
from test_v02_c_walk_runtime import Trace
from test_v02_frontier_goal import FrontierWorld


class MotiveWorld(FrontierWorld):
    def __init__(self, *, hunger, stock, danger):
        super().__init__(hunger=hunger)
        self.handlers["ACQUIRE"] = None
        self.handlers["LOOK"] = None
        self.stock, self.danger = stock, danger

    async def observe(self):
        frame = await super().observe()
        states = tuple(s for s in frame.percepts if s.type not in {"Inventory", "Threat"})
        stock = tuple(State("Inventory", self.stock if name == "bread" else 0, name)
                      for name in minecraft_food_profile()["edible"])
        return replace(
            frame, percepts=(*states, *stock, State("Threat", self.danger)),
            observed_objects=ObservedObjects("minecraft:overworld", 1, (), (ObservedDrop(999, 1, "stick"),)),
            look_focus=LookView("minecraft:overworld", 1, pi, (0, 64, 0)),
        )


@pytest.mark.parametrize(("hunger", "stock", "primary", "aliases"), [
    (20, 4, AREA_GOAL, ()),
    (20, 0, FOOD_RESERVE_GOAL, (AREA_GOAL,)),
    (10, 0, HUNGER_GOAL, (AREA_GOAL,)),
])
def test_actual_context_one_physical_choice_per_independent_motive(tmp_path, hunger, stock, primary, aliases):
    async def run():
        root = tmp_path / "self"
        create(root, "必要な物を探し、周囲も調べたい。", [], world="minecraft")
        body, backend = MotiveWorld(hunger=hunger, stock=stock, danger=0), Trace()
        stop, worker, session = await started(root, backend, body, explore_regions=True)
        try:
            await until(lambda: session.execution.defers == 1)
            cap = session.execution.capability
            rows = tuple(c for c in cap.candidates(goal_limit=None) if c.frontier or c.skill.operation == "LOOK")
            assert {c.skill.operation for c in rows} == {"MOVE", "LOOK"}
            assert len(rows) == len({c.skill for c in rows}) == 2
            assert all(c.goal_id == primary and c.motive_refs == aliases for c in rows)
            raw = tuple(c for c in cap.candidates(goal_limit=None, all_motives=True)
                        if c.frontier or c.skill.operation == "LOOK")
            assert len(raw) == 2 * (1 + len(aliases))
            physical = tuple(c for c in session.execution.cognition.context._last_choices
                             if c.frontier or c.skill.operation == "LOOK")
            assert len(physical) == 2 and len({c.skill for c in physical}) == 2
            assert not session.execution.cognition.context.presentable()
            assert all(c.goal_id == primary and c.motive_refs == aliases for c in physical)
            offered = [r for r in backend.prompts[0].values() if r != "DEFER"
                       and r["skill"]["operation"] in ("MOVE", "LOOK")]
            assert len(offered) == 2
            assert all(r["goal_id"] == primary and tuple(r.get("motive_refs", ())) == aliases
                       for r in offered)
            # Danger is context while an independent Body grant still exists.
            # Both motives retain their actual bindings without inventing a route.
            body.danger = 1
            await session.perception.wait_through(body.update())
            retained = cap._frontier_offers()
            assert retained and {c.skill.operation for c in retained} == {"MOVE", "LOOK"}
            assert {c.goal_id for c in retained} == {primary, *aliases}
            assert not body.operations
        finally:
            stop.set()
            await asyncio.wait_for(worker, 3)
    asyncio.run(run())


def test_weak_reviewed_reserve_does_not_replace_valuable_exploration_and_hunger_keeps_rank():
    skill = Skill("MOVE", "MOVE", "StepOpen", "frontier:1:16")
    ordinary = Candidate(skill, AREA_GOAL, .07)
    exhausted = Candidate(skill, FOOD_RESERVE_GOAL, .03, frontier_reviewed=True)
    immediate_hunger = replace(exhausted, goal_id=HUNGER_GOAL)
    result, = aggregate_candidates((ordinary, exhausted))
    assert result.goal_id == AREA_GOAL and result.score == ordinary.score
    assert result.motive_refs == (FOOD_RESERVE_GOAL,)
    result, = aggregate_candidates((ordinary, immediate_hunger))
    assert result.goal_id == HUNGER_GOAL and result.score == immediate_hunger.score
    assert result.frontier_reviewed and result.motive_refs == (AREA_GOAL,)


def test_actual_move_rebind_preserves_only_selected_still_qualified_secondary(tmp_path):
    async def run():
        root = tmp_path / "self"
        create(root, "食料を備え、周囲も調べたい。", [], world="minecraft")
        body, backend = MotiveWorld(hunger=20, stock=0, danger=0), Trace()
        stop, worker, session = await started(root, backend, body, explore_regions=True)
        try:
            await until(lambda: session.execution.defers == 1)
            cap = session.execution.capability
            ordinary, = (c for c in cap.candidates(goal_limit=None, all_motives=True)
                         if c.frontier and c.goal_id == AREA_GOAL)
            reserve, = (c for c in cap.candidates(goal_limit=None, all_motives=True)
                        if c.frontier and c.goal_id == FOOD_RESERVE_GOAL)
            # Simulate the existing reviewed, low-value reserve rank, not a
            # different operational binding or an invented authority.
            selected, = aggregate_candidates((ordinary, replace(reserve, score=.03)))
            assert selected.goal_id == AREA_GOAL and selected.motive_refs == (FOOD_RESERVE_GOAL,)
            rebound = session.execution.current_move(selected)
            assert rebound is not None and rebound.motive_refs == selected.motive_refs
            # A later qualification cannot add a motive the decision did not select.
            assert session.execution.current_move(ordinary).motive_refs == ()
            body.stock = 4
            await session.perception.wait_through(body.update())
            rebound = session.execution.current_move(selected)
            assert rebound is not None and rebound.goal_id == AREA_GOAL
            assert rebound.motive_refs == ()
            assert not body.operations
        finally:
            stop.set()
            await asyncio.wait_for(worker, 3)
    asyncio.run(run())


def test_rebind_requires_same_execution_binding_and_no_unselected_motive():
    from types import SimpleNamespace

    from relay_v02.area_exploration import FrontierAttempt
    from relay_v02.execution import Execution

    scope = ("self", "session", 1, "world", 1)
    route = FrontierAttempt(scope, (0, 64, 0), (1000, 0), "forward", ())
    current = Candidate(Skill("MOVE", "MOVE", "StepOpen", "frontier:1:16"),
                        AREA_GOAL, .07, frontier=route)
    selected = replace(current, motive_refs=(FOOD_RESERVE_GOAL,))
    matching = replace(current, goal_id=FOOD_RESERVE_GOAL)
    different = replace(matching, frontier=replace(route, heading=(0, 1000)))
    new = replace(current, goal_id=HUNGER_GOAL)
    assert Execution.rebind_motive_refs(SimpleNamespace(), selected, current, (different, new)).motive_refs == ()
    assert Execution.rebind_motive_refs(SimpleNamespace(), selected, current, (matching, new)).motive_refs == (
        FOOD_RESERVE_GOAL,
    )
