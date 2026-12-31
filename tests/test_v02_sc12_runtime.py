"""Actual Runtime subscriptions: each SC12 concern receives a scoped stimulus."""

import asyncio
import json
from dataclasses import replace

import pytest

from relay_v02.chat import Speech
from relay_v02.observations import EnvironmentCell, ObservedBlock, ObservedObjects
from relay_v02.perception import Frame, State
from relay_v02.plugins import MockBackend, MockWorldBody
from relay_v02.storage import create
from test_v02_a2 import until
from test_v02_b1_stop import started

LEVEL = "minecraft:overworld"
FLOWER = EnvironmentCell(LEVEL, 1, 0, 64, -1, "flower")
OAK = ObservedObjects(LEVEL, 1, (ObservedBlock(1, 65, 3, "oak_log"),), ())


class HandbookWorld(MockWorldBody):
    """Typed test observations; no game effects are available in this CPU fixture."""

    def __init__(self):
        super().__init__()
        self.handlers = dict.fromkeys((
            "MOVE", "EAT", "REST", "ATTACK", "DIG", "ACQUIRE", "CRAFT", "PLACE", "SLEEP", "CHAT",
        ))
        self.writes = []

    def publish(self, states=None, **witness):
        self.sequence += 1
        if states is None:
            states = State("BodyHealth", 20), State("BodyHunger", 20)
        self.frames.put_nowait(Frame(
            *self.identity, self.sequence, self.sequence * 500, states, **witness,
        ))
        return self.sequence

    async def operate(self, operation, target, ref):
        self.writes.append((operation, target))
        raise AssertionError("the observed motive and a DEFER do not execute a game operation")


class ReviewOptions(MockBackend):
    def __init__(self):
        self.views = []

    async def select(self, prompt, identifiers):
        view = json.loads(prompt)
        self.views.append(view)
        return next(key for key in identifiers if view["options"][key] == "DEFER")


def sample(hunger, *, inventory=0, danger=False):
    return (
        State("BodyHealth", 16), State("BodyHunger", hunger), State("Daylight", 0),
        State("Inventory", 1, "bread"), State("Inventory", inventory, "oak_log"),
        State("Inventory", 0, "oak_planks"), State("CraftReady", int(bool(inventory))),
        State("Stationary", 1), State("HandReady", 1), State("NearbyReady", 1),
        State("StepTarget", 2), State("StepOpen", 1), State("AtStep", 0),
        State("PositionX", 0), State("PositionY", 64), State("PositionZ", 0),
        State("Threat", int(danger)),
        State("HostileEntity", 7 if danger else None),
        State("HostileSeenSince", 3 if danger else None), State("HostileInReach", int(danger)),
        State("Sleeping", 0), State("BedX", None if danger else 0),
        State("BedY", None if danger else 64), State("BedZ", None if danger else 3),
    )


def test_the_sc12_concerns_and_combat_react_on_the_normal_runtime_without_forcing_action(tmp_path):
    root = tmp_path / "self"
    create(root, "私は順番に観察する。", [])

    async def case():
        world, backend = HandbookWorld(), ReviewOptions()
        stop, runner, session = await started(root, backend, world)
        p, cap = session.perception, session.execution.capability
        seen = {}
        try:
            await p.wait_through(world.publish(
                sample(18), observed_entity_kinds=("pig",), environment_cells=(FLOWER,),
                observed_objects=OAK, observed_player_presence=True,
                gather_offers=(("DIG", "dig:" + "a" * 32),),
            ))
            seen.update(cap.goals)

            await p.wait_through(world.publish(
                sample(17, inventory=1, danger=True),
                environment_cells=(replace(FLOWER, kind="air"),), observed_player_presence=None,
            ))
            seen.update(cap.goals)
            # Actual independent fatigue cue: observed movement with hunger falling.
            moving = tuple(
                replace(state, value=0) if state.type == "Stationary" else state
                for state in sample(16)
            )
            await p.wait_through(world.publish(moving))
            assert "fatigue:REST:self" in cap.goals
            seen.update(cap.goals)
            await p.wait_through(world.publish(
                (), speech=(Speech(1, "何してる？", "fixture-other", "fixture-route"),),
            ))
            seen.update(cap.goals)
            families = {
                {"materials": "acquisition"}.get(goal_id.partition(":")[0], goal_id.partition(":")[0])
                for goal_id, goal in seen.items() if goal.strength > 0
            }
            assert families == {
                "hunger", "recovery", "threat", "combat", "fatigue", "destruction", "creation",
                "acquisition", "reproduction", "social", "communication", "exploration", "causal",
            }
            passive = {key for key, goal in seen.items() if goal.advisory}
            assert {"destruction", "reproduction", "social"} <= {
                key.partition(":")[0] for key in passive
            }
            assert all(candidate.goal_id not in passive for candidate in cap.candidates())
            await until(lambda: backend.views)
            assert not world.writes
            assert all(
                value == "DEFER" or value["goal_id"] not in passive
                for view in backend.views for value in view["options"].values()
            )
        finally:
            stop.set()
            await asyncio.wait_for(runner, 2)

    asyncio.run(case())


@pytest.mark.parametrize(("skill", "health"), [("REST", 16), ("SLEEP", 20)])
def test_stationary_only_regain_reaches_ordinary_select(tmp_path, skill, health):
    root = tmp_path / "self"
    create(root, "私は休める時に休む。", [])

    async def case():
        world, backend = HandbookWorld(), ReviewOptions()
        world.handlers = {skill: None}
        stop, runner, session = await started(root, backend, world)
        p, cap = session.perception, session.execution.capability

        def upright(hunger, stationary):
            # Existing bed, readiness and other facts remain byte-for-byte stable.
            return (
                State("BodyHealth", health), State("BodyHunger", hunger),
                State("Stationary", stationary), State("Daylight", 0), State("Threat", 0),
                State("Sleeping", 0), State("Resting", 0),
                State("BedX", 2), State("BedY", 64), State("BedZ", 3),
                State("HandReady", 1), State("NearbyReady", 1),
            )

        try:
            await p.wait_through(world.publish(upright(20, 0)))
            hunger = 19 if skill == "SLEEP" else 20
            await p.wait_through(world.publish(upright(hunger, 0)))
            assert not tuple(cap.candidates()) and not backend.views
            await p.wait_through(world.publish(upright(hunger, 1)))
            await until(lambda: backend.views)
            assert len(backend.views) == 1
            assert [
                option["skill"]["skill_id"] for option in backend.views[0]["options"].values()
                if option != "DEFER"
            ] == [skill]
            assert not world.writes
        finally:
            stop.set()
            await asyncio.wait_for(runner, 2)

    asyncio.run(case())
