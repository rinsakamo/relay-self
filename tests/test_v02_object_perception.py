"""Bounded native object observations are facts, not movement or inventory authority."""

import asyncio
import json
from dataclasses import replace

import pytest

from adapters.mineflayer.python_protocol import (
    MineflayerAdapterProtocolError,
    MineflayerLaunchConfig,
    parse_mineflayer_line,
)
from adapters.mineflayer.v02_live import LiveBody
from adapters.mineflayer.v02_observe import MineflayerObservationBody
from relay_v02.decision import Capability, TargetMatch
from relay_v02.memory import memory
from relay_v02.perception import Perception
from relay_v02.storage import create
from test_mineflayer_process_session import ShutdownProcess, observation_line, started_line


def envelope(sequence=2, kind="entities", *, level="minecraft:overworld", epoch=1, item="apple"):
    row = json.loads(observation_line())
    row["seq"], row["kind"] = sequence, kind
    s = row["snapshot"]
    s.update(
        food=18, inventory=[], actor={"entity_id": 1, "spawn_seq": 1},
        readiness={"hand": True, "nearby": True},
        observed_objects={
            "level": level,
            "epoch": epoch,
            "blocks": [
                {"x": 1, "y": 65, "z": 0, "block": "oak_log"},
                {"x": 2, "y": 64, "z": 0, "block": "chest"},
            ],
            "drops": [{"entity_id": 7, "born_seq": 1, "item": item}],
        },
    )
    s["nearby_entities"] = [
        {"id": 7, "name": "item", "type": "other", "distance": 3,
         "position": {"x": 1, "y": 64, "z": -1}},
    ]
    s["nearby_entities_coverage"]["candidate_count"] = 1
    return row


def wire(row):
    return (json.dumps(row) + "\n").encode()


@pytest.mark.parametrize("live", [False, True])
def test_object_projection_through_the_actual_body_reader(live, monkeypatch, tmp_path):
    config = MineflayerLaunchConfig(port=25566, version="1.21.8", chat="receive" if live else "off")
    first = json.loads(started_line())
    first["config"]["port"] = config.port
    first["config"]["version"] = config.version
    if live:
        first["config"]["chat"] = config.chat
    spawn = envelope(1, "spawn", item=None)
    sight = envelope()
    no_objects = envelope(3, "move")
    del no_objects["snapshot"]["observed_objects"]
    p = Perception("fixture-self", "runtime-session")
    process = ShutdownProcess(list(map(wire, (first, spawn, sight, no_objects))), 4)

    async def child(*args, **kwargs):
        return process

    monkeypatch.setattr(asyncio, "create_subprocess_exec", child)
    body = LiveBody(config, journal=None, operations=frozenset()) if live else (
        MineflayerObservationBody(config)
    )

    async def run():
        try:
            operations = await body.connect(p.self_id, p.session_id)
            assert not operations
            f1, f2 = await body.observe(), await body.observe()
            assert p.receive(f1) and p.receive(f2)
            assert f1.observed_objects.drops[0].item_status == "UNKNOWN"
            assert f2.observed_objects.drops[0].item_status == "OBSERVED"
            assert f2.observed_objects.drops[0].item == "apple"
            assert f1.observed_objects.drops[0].key == f2.observed_objects.drops[0].key
            assert f1.observed_objects.blocks[0].key == f2.observed_objects.blocks[0].key
            assert [block.kind for block in f2.observed_objects.blocks] == ["trunk", "chest"]
            assert f2.observed_objects.scope == ("minecraft:overworld", 1)
            assert (p.body_frame.session_id, p.body_frame.sequence) == ("runtime-session", 2)
            # Observing a loose apple does not stock the actor's inventory.
            state_root = tmp_path / "classified"
            self_id = create(state_root, "fixture", [], world="minecraft")
            with memory(state_root, self_id) as db:
                assert Capability(p, db)._food_match() == ((), TargetMatch.MISSING)
            assert Capability(p, None)._food_match() == ((), TargetMatch.UNKNOWN)
            assert p.receive(await body.observe())
            assert not p.receive(f1) and not p.receive(replace(f2, session_id="other"))
            assert p.body_frame.observed_objects is None
            assert not process.stdin.writes
        finally:
            await body.close()

    asyncio.run(run())


@pytest.mark.parametrize("bad", [
    "air", "duplicate_cell", "different_level", "future_birth", "no_actor", "dead",
    "missing_registry_row", "non_item_registry_row", "too_far", "over_cap", "invented_kind",
])
def test_bad_native_object_witness_is_rejected(bad):
    row = envelope()
    snapshot = row["snapshot"]
    objects = snapshot["observed_objects"]
    if bad == "air":
        objects["blocks"][0]["block"] = "air"
    elif bad == "duplicate_cell":
        objects["blocks"][1] = {**objects["blocks"][0], "block": "chest"}
    elif bad == "different_level":
        snapshot["environment_cells"] = [
            {"level": "other", "epoch": 1, "x": 1, "y": 64, "z": 2, "kind": "flower"},
        ]
    elif bad == "future_birth":
        objects["drops"][0]["born_seq"] = row["seq"] + 1
    elif bad == "no_actor":
        del snapshot["actor"]
    elif bad == "dead":
        row["kind"] = "death"
        snapshot["health"] = 0
    elif bad == "missing_registry_row":
        snapshot["nearby_entities"] = []
        snapshot["nearby_entities_coverage"]["candidate_count"] = 0
    elif bad == "non_item_registry_row":
        snapshot["nearby_entities"][0]["name"] = "zombie"
    elif bad == "too_far":
        snapshot["nearby_entities"][0]["position"]["x"] += 50
    elif bad == "over_cap":
        objects["drops"] *= 17
    elif bad == "invented_kind":
        objects["drops"][0]["item"] = "unknown"
    with pytest.raises(MineflayerAdapterProtocolError):
        parse_mineflayer_line(wire(row).decode())


def test_same_cell_in_new_level_epoch_has_a_different_scope():
    first = parse_mineflayer_line(wire(envelope()).decode()).snapshot.observed_objects
    second = parse_mineflayer_line(wire(envelope(3, level="minecraft:the_nether", epoch=2)).decode())
    second = second.snapshot.observed_objects
    assert first.blocks[0].key == second.blocks[0].key
    assert first.scope != second.scope


def test_a_body_boundary_does_not_retain_last_objects():
    from relay_v02.perception import Frame, State

    p = Perception("self", "session")
    first = parse_mineflayer_line(wire(envelope()).decode()).snapshot.observed_objects
    current = Frame("self", "session", 2, 0, (State("BodyHealth", 20),), observed_objects=first)
    assert p.receive(current)
    assert p.receive(Frame("self", "session", 3, 1, (State("BodyHealth", 0),), body_change="DIED"))
    assert p.body_frame.observed_objects is None
    assert not p.receive(replace(current, sequence=4))
    assert p.receive(Frame("self", "session", 5, 2, (State("BodyHealth", 20),), body_change="RESTORED"))
    assert p.body_frame.observed_objects is None


def test_drop_membership_agrees_with_native_inclusive_radius_rounding():
    row = envelope()
    snapshot = row["snapshot"]
    snapshot["position"] = {"x": 0, "y": 64, "z": 0}
    native = snapshot["nearby_entities"][0]
    native["position"] = {"x": 12.196481319327072, "y": 64.03369685361777, "z": 10.355902082839625}
    native["distance"] = 16  # Same square-sum/sqrt as Node; math.dist differs by 1 ulp.
    result = parse_mineflayer_line(wire(row).decode())
    assert result.snapshot.observed_objects.drops[0].item == "apple"
    native["position"]["x"] += 0.01
    with pytest.raises(MineflayerAdapterProtocolError, match="objects outside"):
        parse_mineflayer_line(wire(row).decode())


def test_native_distinct_block_names_with_same_legacy_class_are_independent():
    row = envelope()
    objects = row["snapshot"]["observed_objects"]
    objects["blocks"][1]["block"] = "spruce_log"
    parsed = parse_mineflayer_line(wire(row).decode())
    assert [b.block for b in parsed.snapshot.observed_objects.blocks] == ["oak_log", "spruce_log"]
    objects["blocks"][1]["block"] = "oak_log"
    with pytest.raises(MineflayerAdapterProtocolError):
        parse_mineflayer_line(wire(row).decode())
