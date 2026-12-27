"""SC12 activity interests use current typed facts and retain actual authority fences."""

from dataclasses import replace

import pytest

from relay_v02.decision import (
    CREATE_GOALS,
    DESTRUCTION_GOAL,
    GATHER_GOAL,
    REPRODUCTION_GOAL,
    Capability,
    Schema,
)
from relay_v02.observations import (
    EnvironmentCell,
    EnvironmentFeature,
    ObservedBlock,
    ObservedDrop,
    ObservedObjects,
)
from relay_v02.perception import Frame, Perception, State
from relay_v02.plugins import SurvivalWorld
from relay_v02.storage import create
from test_v02_a2 import Trace, exercise, until

REPRODUCTION = REPRODUCTION_GOAL
DESTRUCTION = DESTRUCTION_GOAL
CRAFT = CREATE_GOALS["CRAFT"][0]
PLACE = "creation:CREATE:placement"
ACTIVITY = {REPRODUCTION, DESTRUCTION}
LEVEL = "minecraft:overworld"
FLOWER = EnvironmentCell(LEVEL, 1, 0, 64, 2, "flower")
TRUNK = ObservedBlock(1, 64, 0, "oak_log")
DIG_REF = "dig:" + "a" * 32
PICKUP_REF = "pickup:" + "b" * 32
BODY = (State("BodyHealth", 20), State("HandReady", 1), State("NearbyReady", 1))


def scene(operations=()):
    perception = Perception("self", "session")
    cap = Capability(perception, None)
    cap.operations = frozenset(operations)
    schema = Schema(cap.replace)
    cap.exploration = schema
    perception.subscribe_frames(schema.observe_surroundings)
    perception.subscribe_frames(schema.observe_activity)
    perception.subscribe_frames(lambda _frame: schema.observe_creation(perception, cap.operations))
    return perception, cap


def put(perception, sequence, *, facts=(), body=BODY, cells=(), blocks=(), drops=(),
        level=LEVEL, epoch=1, **kwargs):
    return perception.receive(Frame(
        "self", "session", sequence, sequence, body + facts,
        environment_cells=cells, observed_objects=(
            ObservedObjects(level, epoch, blocks, drops) if blocks or drops else None
        ), **kwargs,
    ))


def test_visible_reproduction_and_destruction_are_distinct_advisory_goals():
    p, cap = scene()
    # A summary feature, a drop of unknown type, and a chest are not stimuli.
    put(p, 1, blocks=(ObservedBlock(1, 64, 0, "chest"),), drops=(ObservedDrop(7, 1, None),),
        environment_features=(EnvironmentFeature("flower", "front", 2),))
    assert not ACTIVITY & cap.goals.keys()

    put(p, 2, cells=(FLOWER,), blocks=(TRUNK,))
    assert ACTIVITY <= cap.goals.keys()
    for key in ACTIVITY:
        goal = cap.goals[key]
        assert goal.advisory and 0 < goal.strength < 0.3 and goal.sequence == 2
    first, second = (cap.goals[key] for key in sorted(ACTIVITY))
    assert not ACTIVITY & {goal.goal_id for goal in cap.selection_goals()}
    assert not tuple(cap.candidates(goal_limit=None))

    put(p, 3, cells=(FLOWER,), blocks=(TRUNK,))
    assert cap.goals[first.goal_id] is first and cap.goals[second.goal_id] is second
    put(p, 4, body=())  # not a body observation, so it cannot withdraw the last view
    assert ACTIVITY <= cap.goals.keys()
    assert not put(p, 3)
    put(p, 5)  # the body is observed but neither exact cell was sampled
    assert cap.goals[first.goal_id] is first and cap.goals[second.goal_id] is second
    put(p, 6, cells=(replace(FLOWER, x=9, kind="air"),), drops=(ObservedDrop(7, 5, "oak_log"),))
    assert cap.goals[first.goal_id] is first and cap.goals[second.goal_id] is second
    put(p, 7, cells=(FLOWER,), blocks=(TRUNK,))
    assert cap.goals[first.goal_id] is first and cap.goals[second.goal_id] is second
    put(p, 8, cells=(replace(FLOWER, kind="air"),), drops=(ObservedDrop(7, 5, "oak_log"),))
    assert REPRODUCTION not in cap.goals and cap.goals[DESTRUCTION].sequence == 2


@pytest.mark.parametrize("scope_source", ["different-level-cell", "new-epoch-object"])
def test_witnessed_scope_change_retires_previous_advisories(scope_source):
    p, cap = scene()
    put(p, 1, cells=(FLOWER,), blocks=(TRUNK,))
    if scope_source == "different-level-cell":
        put(p, 2, cells=(replace(FLOWER, level="minecraft:the_nether", x=9, kind="air"),))
    else:
        put(p, 2, blocks=(ObservedBlock(3, 64, 3, "chest"),), epoch=2)
    assert not ACTIVITY & cap.goals.keys()


@pytest.mark.parametrize("replacement", ["air", "birch_log"])
def test_oak_requires_exact_same_cell_replacement(replacement):
    p, cap = scene()
    put(p, 1, cells=(FLOWER,), blocks=(TRUNK,))
    prior = cap.goals[DESTRUCTION]
    put(p, 2, blocks=(replace(TRUNK, x=9, block="birch_log"),))
    assert cap.goals[DESTRUCTION] is prior
    if replacement == "air":
        put(p, 3, cells=(EnvironmentCell(LEVEL, 1, TRUNK.x, TRUNK.y, TRUNK.z, "air"),))
    else:
        put(p, 3, blocks=(replace(TRUNK, block=replacement),))
    assert REPRODUCTION in cap.goals
    if replacement == "air":
        assert DESTRUCTION not in cap.goals
    else:
        assert cap.goals[DESTRUCTION].sequence == 3
        assert replacement in cap.goals[DESTRUCTION].description


def test_conflicting_cell_records_are_not_known_loss_and_positive_new_cells_update():
    p, cap = scene()
    put(p, 1, cells=(FLOWER,), blocks=(TRUNK,))
    flower, oak = cap.goals[REPRODUCTION], cap.goals[DESTRUCTION]
    # The independently typed summaries disagree about that precise cell.
    put(p, 2, cells=(EnvironmentCell(LEVEL, 1, TRUNK.x, TRUNK.y, TRUNK.z, "air"),), blocks=(TRUNK,))
    assert cap.goals[REPRODUCTION] is flower and cap.goals[DESTRUCTION] is oak
    put(p, 3, cells=(replace(FLOWER, z=3),), blocks=(replace(TRUNK, x=2),))
    assert cap.goals[REPRODUCTION].sequence == cap.goals[DESTRUCTION].sequence == 3
    assert not tuple(cap.candidates(goal_limit=None))
    put(p, 4, blocks=(ObservedBlock(FLOWER.x, FLOWER.y, 3, "chest"),))
    assert REPRODUCTION not in cap.goals and cap.goals[DESTRUCTION].sequence == 3


def test_destruction_does_not_reuse_threat_or_grant_attack_and_clears_at_life_edge():
    p, cap = scene({"ATTACK", "DIG", "ACQUIRE"})
    put(p, 1, cells=(FLOWER,), blocks=(TRUNK,))
    assert ACTIVITY <= cap.goals.keys()
    assert not tuple(cap.candidates(goal_limit=None))

    put(p, 2, body=(State("BodyHealth", 0),), body_change="DIED")
    assert not ACTIVITY & cap.goals.keys()
    assert not put(p, 3, cells=(FLOWER,), blocks=(TRUNK,))
    put(p, 4, cells=(FLOWER,), body_change="RESTORED")
    assert REPRODUCTION in cap.goals and DESTRUCTION not in cap.goals
    assert not tuple(cap.candidates(goal_limit=None))


@pytest.mark.parametrize("operation, ref, skill_id", [
    ("DIG", DIG_REF, "DIG"), ("ACQUIRE", PICKUP_REF, "PICKUP"),
])
def test_creation_and_acquisition_keep_original_choices_despite_advisory_goals(operation, ref, skill_id):
    p, cap = scene({"CRAFT", "PLACE", operation})
    site = "minecraft:overworld@1:1:64:0"
    put(p, 1, cells=(FLOWER,), blocks=(TRUNK,), gather_offers=((operation, ref),), facts=(
        State("Inventory", 1, "oak_log"), State("Inventory", 0, "oak_planks"),
        State("CraftReady", 1), State("CraftReady", 1, "oak_planks"), State("PlaceCell", 0, site),
    ))
    assert ACTIVITY <= cap.goals.keys()
    assert {(row.goal_id, row.skill.skill_id, row.skill.target) for row in cap.candidates()} == {
        (CRAFT, "CRAFT", "oak_planks"), (GATHER_GOAL, skill_id, ref),
    }
    assert cap.goals[CRAFT].strength == cap.goals[GATHER_GOAL].strength == 0.3

    put(p, 2, cells=(FLOWER,), blocks=(TRUNK,), facts=(
        State("Inventory", 0, "oak_log"), State("Inventory", 4, "oak_planks"),
        State("CraftReady", 0), State("PlaceCell", 0, site),
    ))
    assert CRAFT not in cap.goals  # Known material consumption closed it.
    assert GATHER_GOAL in cap.goals  # No present offer is not evidence that it was completed.
    assert [(c.goal_id, c.skill.skill_id, c.skill.target) for c in cap.candidates()] == [
        (PLACE, "PLACE", site)
    ]


def test_advisory_facts_do_not_wake_model_or_take_an_ordinary_select_slot(tmp_path):
    class SeenActivity(SurvivalWorld):
        async def observe(self):
            frame = await super().observe()
            return replace(frame, environment_cells=(FLOWER,),
                           observed_objects=ObservedObjects(LEVEL, 1, (TRUNK,), ()))

    root = tmp_path / "self"
    create(root, "fixture", [])
    world = SeenActivity(health=20, hunger=20, bread=1)
    backend = Trace("B")

    async def check(session):
        assert ACTIVITY <= session.execution.capability.goals.keys()
        assert backend.prompts == []
        assert session.execution.cognition.context.compile(4096) is None
        world.hunger = 19  # .05; at or below each advisory Goal.
        world.publish()
        await until(lambda: session.execution.defers == 1)

    exercise(root, world, [], backend, check)
    (prompt,) = backend.prompts
    assert tuple(prompt["options"]) == ("A", "B")
    assert prompt["options"]["A"]["skill"]["skill_id"] == "EAT"
    assert prompt["options"]["B"] == "DEFER"
    assert world.bread == 1
