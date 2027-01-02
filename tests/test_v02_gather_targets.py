from dataclasses import replace
from types import SimpleNamespace as NS

import pytest

from adapters.mineflayer.v02_gather import (
    Collection,
    GatherObservation,
    food_drop_offers,
    gather_binding,
    gather_bindings,
    gather_evidence,
)
from relay_v02.decision import GATHER_GOAL, Capability, Schema
from relay_v02.observations import ObservedBlock, ObservedDrop, ObservedObjects
from relay_v02.perception import Frame, Perception, State


def row(*, block=True, drop=False, count=0, proof=None, actor=None, seq=10, request="x:before", item="oak_log"):
    objects = ObservedObjects(
        "minecraft:overworld", 1,
        (ObservedBlock(0, 1, 2, "oak_log"),) if block else (),
        (ObservedDrop(8, 5, item),) if drop else (),
    ) if block or drop else None
    return NS(
        session_id="native", seq=seq, request_id=request,
        snapshot=NS(
            actor=actor or NS(entity_id=9, spawn_seq=2), health=20, hand_ready=True,
            nearby_ready=True, position=NS(x=0.5, y=1, z=0.5), observed_objects=objects,
            nearby_entities=(NS(entity_id=8, name="item", distance=0.25),) if drop else (),
            nearby_entities_coverage=NS(truncated=False),
            inventory=(NS(slot=10, name=item, count=count),) if count else (),
            gather=proof,
        ),
    )


def test_only_exact_server_removal_matches_selected_material_cell():
    before = row()
    target, coordinates = gather_binding("DIG", before)
    assert coordinates == (0, 1, 2) and target.startswith("dig:")
    facts = GatherObservation("x:before", "minecraft:overworld", 1, coordinates, ())
    after = row(block=False, proof=facts, seq=12, request="x:after:0")
    assert gather_evidence("DIG", target, before, after) == {"block": [0, 1, 2], "level": "minecraft:overworld"}
    assert gather_evidence("DIG", target, before, row(block=False)) is None
    assert gather_evidence("DIG", "dig:foreign", before, after) is None
    foreign = row(block=False, proof=facts, seq=12, actor=NS(entity_id=9, spawn_seq=3))
    assert gather_evidence("DIG", target, before, foreign) is None


def test_pickup_requires_same_birth_and_exact_inventory_increment():
    before = row(block=False, drop=True)
    target, _ = gather_binding("ACQUIRE", before)
    proof = GatherObservation("x:before", "minecraft:overworld", 1, None, (Collection(8, 5, 2),))
    after = row(block=False, count=2, proof=proof, seq=12, request="x:after:0")
    assert gather_evidence("ACQUIRE", target, before, after) == {"entity": 8, "born_seq": 5, "count": [0, 2]}
    assert gather_evidence("ACQUIRE", target, before, row(block=False, count=1, proof=proof)) is None
    proof = GatherObservation("x:before", "minecraft:overworld", 1, None, (Collection(8, 6, 2),))
    assert gather_evidence("ACQUIRE", target, before, row(block=False, count=2, proof=proof)) is None


@pytest.mark.parametrize("cause", ("unloaded", "unready", "far"))
def test_no_dig_offer_for_unusable_material(cause):
    before = row()
    if cause == "unloaded":
        before.snapshot.observed_objects = None
    elif cause == "unready":
        before.snapshot.hand_ready = False
    else:
        before.snapshot.position.z = 10
    assert gather_binding("DIG", before) is None


def test_gather_motive_survives_missing_proof_without_a_candidate():
    changes = []
    p = Perception("self", "session")
    cap = Capability(p, None)
    cap.operations = {"DIG"}
    def record(goal):
        changes.append(goal)
        cap.replace(goal)

    schema = Schema(record)
    p.subscribe_frames(schema.observe_surroundings)
    first = Frame("self", "session", 1, 100, (State("BodyHealth", 20),))
    assert p.receive(first)
    assert not changes and not list(cap.candidates())
    offers = (("DIG", gather_binding("DIG", row())[0]),)
    assert p.receive(replace(first, sequence=2, gather_offers=offers))
    assert [c.skill.operation for c in cap.candidates()] == ["DIG"]
    assert p.receive(replace(first, sequence=3))
    assert p.receive(replace(first, sequence=4))
    assert GATHER_GOAL in cap.goals and not list(cap.candidates())
    assert p.receive(replace(first, sequence=5, gather_offers=offers))
    assert [c.skill.operation for c in cap.candidates()] == ["DIG"]
    assert p.receive(replace(first, sequence=6, percepts=(State("Inventory", 1, "oak_log"),)))
    assert GATHER_GOAL not in cap.goals and not list(cap.candidates())
    assert [(goal.goal_id, goal.strength, goal.sequence) for goal in changes] == [
        (GATHER_GOAL, 0.3, 2), (GATHER_GOAL, 0.0, 6)
    ]


def test_pickup_food_requires_independent_exact_own_collection_and_stock():
    before = row(block=False, drop=True, item="porkchop")
    ((item, target),) = food_drop_offers(before)
    assert item == "porkchop"
    assert gather_binding("ACQUIRE", before) is None
    assert gather_binding("ACQUIRE", before, target) == (target, (8, 5))
    proof = GatherObservation("x:before", "minecraft:overworld", 1, None, (Collection(8, 5, 2),))
    after = row(block=False, count=2, item=item, proof=proof, seq=12, request="x:after:0")
    assert gather_evidence("ACQUIRE", target, before, after)["count"] == [0, 2]
    assert gather_evidence("ACQUIRE", target, before, row(block=False, count=2, item=item, seq=12)) is None
    after.snapshot.inventory = (NS(slot=10, name="apple", count=2),)
    assert gather_evidence("ACQUIRE", target, before, after) is None
    before.snapshot.nearby_entities[0].distance = 1.0
    assert food_drop_offers(before) == ()


def test_stock_and_observed_drop_do_not_remove_other_physical_bindings():
    before = row(drop=True, count=1)
    original = before.snapshot.observed_objects
    before.snapshot.observed_objects = replace(original, blocks=(*original.blocks, ObservedBlock(1, 1, 2, "short_grass")))
    physical = gather_bindings("DIG", before)
    assert {kind for _, _, kind in physical} == {"oak_log", "short_grass"}
    assert len(physical) == 2 and len(gather_bindings("ACQUIRE", before)) == 1
    second = physical[1]
    assert gather_binding("DIG", before, second[0]) == second[:2]


@pytest.mark.parametrize("item", ("wooden_pickaxe", "iron_sword", "iron_ingot", "coal", "torch"))
def test_newly_observed_non_food_inventory_uses_same_pickup_proof(item):
    before = row(block=False, drop=True, item=item)
    target, _ = gather_binding("ACQUIRE", before)
    proof = GatherObservation("x:before", "minecraft:overworld", 1, None, (Collection(8, 5, 1),))
    after = row(block=False, count=1, item=item, proof=proof, seq=12)
    assert gather_evidence("ACQUIRE", target, before, after)["count"] == [0, 1]
    assert food_drop_offers(before) == ()
    before.snapshot.observed_objects = replace(before.snapshot.observed_objects, drops=(ObservedDrop(8, 5, None),))
    assert gather_binding("ACQUIRE", before) is None


def test_unlisted_visible_block_can_offer_removal_not_unobserved_reward():
    before = row()
    before.snapshot.observed_objects = replace(before.snapshot.observed_objects, blocks=(
        ObservedBlock(0, 1, 2, "iron_ore"),
    ))
    target, cell = gather_binding("DIG", before)
    assert cell == (0, 1, 2)
    assert gather_evidence("DIG", target, before, row(block=False, seq=12)) is None
    for cell in (ObservedBlock(0, 0, 0, "iron_ore"), ObservedBlock(0, 1, 0, "iron_ore")):
        before.snapshot.observed_objects = replace(before.snapshot.observed_objects, blocks=(cell,))
        assert gather_binding("DIG", before) is None


def test_stone_ordinary_sight_is_not_automatically_a_wall_review_target():
    from adapters.mineflayer.v02_gather import terrain_dig_source
    before = row()
    stone = ObservedBlock(0, 1, 2, "stone")
    before.snapshot.observed_objects = replace(before.snapshot.observed_objects, blocks=(stone,))
    assert gather_binding("DIG", before)[1] == (0, 1, 2)
    assert not terrain_dig_source(before, (0, 1, 2), "stone")
    before.snapshot.observed_objects = replace(before.snapshot.observed_objects, blocks=(), adjacent_walls=(stone,))
    assert gather_binding("DIG", before) is None
    near = ObservedBlock(0, 1, 1, "stone")
    before.snapshot.observed_objects = replace(before.snapshot.observed_objects, adjacent_walls=(near,))
    assert gather_binding("DIG", before)[1] == (0, 1, 1)
    assert terrain_dig_source(before, (0, 1, 1), "stone")


def test_native_positive_dig_grant_preserves_visibility_and_exact_target():
    source = row()
    objects = source.snapshot.observed_objects
    block = objects.blocks[0]
    source.snapshot.observed_objects = replace(objects, dig_grants=())
    assert source.snapshot.observed_objects.blocks == (block,)
    assert gather_binding("DIG", source) is None
    source.snapshot.observed_objects = replace(objects, dig_grants=((block, (22, 77, 500)),))
    assert gather_binding("DIG", source) is not None
    from adapters.mineflayer.v02_gather import dig_signatures
    assert dig_signatures(source) == ((gather_binding("DIG", source)[0], (22, 77, 500)),)


def test_dig_same_grant_blocks_no_effect_replay_until_related_change():
    from relay_v02.decision import Skill, repeat_blocked
    ref = gather_binding("DIG", row())[0]
    skill = Skill("DIG", "DIG", "Gather", ref)
    old = {"gather_refs": [ref], "dig_grants": {ref: [22, -1, 5000]}}
    last = {"reason": "STALE_TARGET", "outcome": None, "before": old,
            "after": old, "before_sequence": 1, "after_sequence": 2}
    assert repeat_blocked(last, skill, {**old, "health": 19})
    assert not repeat_blocked(last, skill, {**old, "dig_grants": {ref: (22, 77, 1000)}})


def test_same_signature_renewal_requires_explicit_denial_not_absence():
    p = Perception("self", "session")
    cap = Capability(p, None)
    ref = gather_binding("DIG", row())[0]
    offer = Frame("self", "session", 1, 100, (State("BodyHealth", 20),),
                  gather_offers=(("DIG", ref),), dig_grants=((ref, (22, 77, 500)),))
    assert p.receive(offer)
    assert cap.dig_observation_epoch(ref) == 0
    assert p.receive(replace(offer, sequence=2, gather_offers=(), dig_grants=()))
    assert p.receive(replace(offer, sequence=3))
    assert cap.dig_observation_epoch(ref) == 0
    assert p.receive(replace(offer, sequence=4, gather_offers=(), dig_grants=(), dig_denials=(ref,)))
    assert p.receive(replace(offer, sequence=5))
    assert cap.dig_observation_epoch(ref) == 5
    assert p.receive(replace(offer, sequence=6))
    assert cap.dig_observation_epoch(ref) == 5
