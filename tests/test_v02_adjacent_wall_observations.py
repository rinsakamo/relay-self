"""Bounded current adjacent wall wire, gather and existing linked proof."""
import json
from dataclasses import replace

import pytest

from adapters.mineflayer.python_protocol import (
    MineflayerAdapterProtocolError,
    parse_mineflayer_line,
)
from adapters.mineflayer.v02_gather import (
    GatherObservation,
    gather_binding,
    gather_bindings,
    gather_evidence,
    gather_inventory_states,
)
from relay_v02.observations import ObservedBlock, ObservedObjects, valid_observed_objects
from test_mineflayer_process_session import observation_line

SCOPE = ("minecraft:overworld", 1)
WALLS = tuple(
    ObservedBlock(x, y, z, "dirt")
    for x, z in ((0, -1), (-1, 0), (1, 0), (0, 1))
    for y in (64, 65)
)


def wire(walls=WALLS, *, ordinary=(), kind="health", seq=2):
    data = json.loads(observation_line())
    data.update(seq=seq, kind=kind)
    if kind == "probe":
        data["request_id"] = "req:before" if seq == 2 else "req:after:0"
    snap = data["snapshot"]
    snap.update(
        health=20, food=20, position={"x": 0.5, "y": 64, "z": 0.5},
        readiness={"hand": True, "nearby": True}, inventory=[],
        actor={"entity_id": 1, "spawn_seq": 1},
        observed_objects={
            "level": SCOPE[0], "epoch": SCOPE[1], "drops": [],
            "blocks": [dict(b.__dict__) for b in ordinary],
            "adjacent_walls": [dict(b.__dict__) for b in walls],
        },
    )
    return data


def decode(data):
    return parse_mineflayer_line(json.dumps(data), gather="dig")


def test_wall_only_observation_preserves_distinct_cells_and_gather_bindings():
    row = decode(wire())
    objects = row.snapshot.observed_objects
    assert objects.blocks == () and objects.adjacent_walls == WALLS
    assert objects.current_blocks == WALLS
    offers = gather_bindings("DIG", row)
    assert {cell for _, cell, _ in offers} == {w.key[:3] for w in WALLS}
    assert len({ref for ref, _, _ in offers}) == 8
    assert {s.subject: s.value for s in gather_inventory_states(row.snapshot, ())}["dirt"] == 0
    assert len(gather_bindings("DIG", row, excluded=(offers[1][0],))) == 7
    assert gather_binding("DIG", row, offers[1][0]) == offers[1][:2]


def test_ordinary_quota_and_exact_overlap_dedup_still_hold():
    ordinary = (WALLS[0], ObservedBlock(0, 64, 3, "oak_log"), ObservedBlock(1, 64, 3, "chest"))
    row = decode(wire(ordinary=ordinary))
    assert row.snapshot.observed_objects.blocks == ordinary
    assert len(row.snapshot.observed_objects.current_blocks) == 10
    dig = gather_bindings("DIG", row)
    # Generic ordinary observations may offer a DIG but are not promoted
    # to adjacent-wall terrain authority. Native still verifies actual cells.
    from adapters.mineflayer.v02_gather import terrain_dig_source
    assert len(dig) == 10 and len({ref for ref, _, _ in dig}) == 10
    assert sum(terrain_dig_source(row, cell, kind) for _, cell, kind in dig) == 8
    assert not terrain_dig_source(row, (1, 64, 3), "chest")
    bad = replace(WALLS[0], block="grass_block")
    with pytest.raises(MineflayerAdapterProtocolError):
        decode(wire(ordinary=(bad,)))


@pytest.mark.parametrize("block", [
    ObservedBlock(0, 63, 0, "dirt"),  # underfoot
    ObservedBlock(0, 64, 0, "dirt"),  # same body cell
    ObservedBlock(1, 64, 1, "dirt"),  # diagonal
    ObservedBlock(0, 66, 1, "dirt"),  # roof
    ObservedBlock(0, 64, 10, "dirt"),  # distant
    ObservedBlock(1, 64, 0, "air"),
    ObservedBlock(1, 64, 0, "unknown"),
    ObservedBlock(1, 64, 0, "water"),
])
def test_improper_wall_cannot_enter_body_projection(block):
    with pytest.raises(MineflayerAdapterProtocolError):
        decode(wire((block,)))


def test_bad_bounds_and_duplicate_walls_rejected():
    for walls in ((*WALLS, WALLS[0]), (WALLS[0], WALLS[0]), ()):
        with pytest.raises(MineflayerAdapterProtocolError):
            decode(wire(walls))
    bad = wire((WALLS[0],))
    bad["snapshot"]["observed_objects"]["adjacent_walls"][0]["x"] = True
    with pytest.raises(MineflayerAdapterProtocolError):
        decode(bad)
    assert not valid_observed_objects(ObservedObjects(*SCOPE, (), (WALLS[0],)))


def test_new_wall_binding_requires_current_hand_and_actor_and_linked_proof():
    before = replace(decode(wire(kind="probe")), request_id="req:before")
    ref, cell = gather_binding("DIG", before)
    assert cell == (0, 64, -1)
    actor = before.snapshot.actor
    for denied in (
        replace(before, snapshot=replace(before.snapshot, hand_ready=False)),
        replace(before, snapshot=replace(before.snapshot, nearby_ready=False)),
        replace(before, snapshot=replace(before.snapshot, actor=None, observed_objects=None)),
    ):
        assert gather_binding("DIG", denied) is None
    after = replace(
        decode(wire(WALLS[1:], kind="probe", seq=4)), request_id="req:after:0",
        snapshot=replace(
            decode(wire(WALLS[1:], seq=4)).snapshot,
            gather=GatherObservation("req:before", *SCOPE, cell, ()),
        ),
    )
    assert gather_evidence("DIG", ref, before, after) == {"block": list(cell), "level": SCOPE[0]}
    changed = replace(after, snapshot=replace(after.snapshot, actor=replace(actor, spawn_seq=3)))
    assert gather_evidence("DIG", ref, before, changed) is None


def test_observed_diggable_solid_not_limited_to_legacy_materials():
    wall = ObservedBlock(1, 64, 0, "oak_log")
    row = decode(wire((wall,)))
    assert gather_bindings("DIG", row)[0][1:] == (wall.key[:3], "oak_log")
