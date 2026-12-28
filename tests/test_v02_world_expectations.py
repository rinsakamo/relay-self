"""Real typed positives, not a model's guesses or missing observations."""

from dataclasses import replace

import pytest

from relay_v02.observations import EnvironmentCell, ObservedBlock, ObservedObjects
from relay_v02.perception import Frame, State
from relay_v02.world_expectations import WorkingWorld

OAK = ObservedBlock(4, 64, -3, "oak_log")
CHEST = replace(OAK, block="chest")
PINE = replace(OAK, block="spruce_log")


def sample(seq, block, vantage=(0, 64, 0), *, actor="self", session="session",
           level="overworld", epoch=1, **kwargs):
    p = tuple(State(axis, value) for axis, value in zip(
        ("PositionX", "PositionY", "PositionZ"), vantage, strict=True,
    ))
    objects = None if block is None else ObservedObjects(level, epoch, (block,), ())
    return Frame(actor, session, seq, seq, p, observed_objects=objects, **kwargs)


def learn(world):
    assert world.observe(sample(1, OAK), 0) is None
    assert world.observe(sample(2, OAK, (1, 64, 0)), 0) is None


def test_same_vantage_is_not_two_witnesses_and_no_guess_or_nearby_cell():
    world = WorkingWorld()
    assert world.observe(sample(1, OAK), 0) is None
    assert world.observe(sample(2, OAK), 0) is None
    assert world.observe(sample(3, CHEST, (1, 64, 0)), 0) is None
    assert world.observe(sample(4, CHEST, (2, 64, 0)), 0) is None
    assert world.observe(sample(5, None, environment_cells=(
        EnvironmentCell("overworld", 1, 4, 64, -3, "air"),
    )), 0) is None
    assert world.observe(sample(6, replace(OAK, x=5)), 0) is None
    assert world.observe(sample(7, OAK), 0).view()["expected"] == "chest"


def test_conflict_is_an_exact_positive_limited_prompt_and_does_not_update_expected():
    world = WorkingWorld()
    learn(world)
    first = sample(3, CHEST)
    found = world.observe(first, 0)
    assert found.view() == {
        "expected": "oak_log", "observed": "chest",
        "expected_sequence": 2, "observation_sequence": 3,
    }
    assert world.matches(found, first, 0, 3)
    assert world.matches(found, first, 0, 67)
    assert not world.matches(found, first, 0, 68)
    repeated = sample(4, CHEST)
    assert world.observe(repeated, 0) is None
    assert world.matches(found, repeated, 0, 4)
    assert not world.matches(replace(found, observation_sequence=4), repeated, 0, 4)
    assert world.observe(sample(5, PINE), 0).view()["expected"] == "oak_log"
    assert world.observe(sample(6, OAK), 0) is None
    assert world.observe(sample(7, CHEST), 0) is None


@pytest.mark.parametrize("later", [None, OAK, PINE])
def test_new_body_frame_without_exact_conflict_revokes_a_queued_question(later):
    world = WorkingWorld()
    learn(world)
    first = sample(3, CHEST)
    found = world.observe(first, 0)
    latest = sample(4, later)
    world.observe(latest, 0)
    assert not world.matches(found, first, 0, 4)
    assert not world.matches(found, latest, 0, 4)


@pytest.mark.parametrize("changed", ["self", "session", "level", "epoch", "body"])
def test_no_comparison_between_worlds_bodies_or_sessions(changed):
    world = WorkingWorld()
    learn(world)
    first = sample(3, CHEST)
    found = world.observe(first, 0)
    kwargs = {
        "self": {"actor": "other-self"}, "session": {"session": "other"},
        "level": {"level": "nether"}, "epoch": {"epoch": 2}, "body": {},
    }[changed]
    now = sample(4, CHEST, **kwargs)
    assert world.observe(now, int(changed == "body")) is None
    assert not world.matches(found, now, int(changed == "body"), 4)


def test_pending_and_confirmed_sites_have_one_fixed_memory_ceiling():
    world = WorkingWorld()
    for index in range(40):
        near = replace(OAK, x=index)
        assert world.observe(sample(index * 2 + 1, near), 0) is None
        assert world.observe(sample(index * 2 + 2, near, (1, 64, 0)), 0) is None
    assert len(world._expected) == 32
    assert world.observe(sample(81, replace(CHEST, x=0)), 0) is None
    latest = world.observe(sample(82, replace(CHEST, x=39)), 0)
    assert latest is not None
    assert world.observe(sample(83, replace(CHEST, x=39)), 0) is None
    assert world.matches(latest, sample(83, replace(CHEST, x=39)), 0, 83)


def test_mismatch_saturation_needs_two_fresh_vantages_to_relearn():
    world = WorkingWorld()
    learn(world)
    for i in range(64):
        now = sample(i+3, replace(OAK, block=f"block_{i}"))
        assert world.observe(now, 0) is not None
    assert len(world._emitted) == 64
    last = replace(OAK, block="block_new")
    assert world.observe(sample(67, last), 0) is None
    for seq in range(68, 170):
        assert world.observe(sample(seq, last), 0) is None
    assert not world._expected and not world._emitted
    assert world.observe(sample(170, last, (1,64,0)), 0) is None
    assert world.observe(sample(171, OAK), 0).view()["expected"] == last.block
