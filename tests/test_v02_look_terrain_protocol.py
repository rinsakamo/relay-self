"""The optional LOOK terrain payload is positive, bounded, and scope-bound."""

import json
import math

import pytest

from adapters.mineflayer.python_protocol import (
    MineflayerAdapterProtocolError,
    parse_mineflayer_line,
)
from relay_v02.look import LookTerrain, focus_prompt
from test_v02_look_surface_protocol import _decode, _probe


def terrain_frame(**overrides):
    frame, sample = _probe()
    pos = frame["snapshot"]["position"]
    row = dict(kind="tree_part", x=math.floor(pos["x"]), y=math.floor(pos["y"]),
               z=math.floor(pos["z"] - 8), block="oak_log")
    row.update(overrides)
    sample["terrain"] = [row]
    return frame, sample


def test_focus_terrain_projects_without_coordinates_and_keeps_legacy_surface():
    frame, sample = terrain_frame()
    view = _decode(frame)
    assert view.terrain == (LookTerrain(**sample["terrain"][0]),)
    prompt = focus_prompt(view, 1)
    assert prompt["front_surface"]["block"] == "stone"
    [observed] = prompt["terrain"]
    assert set(observed) == {"kind", "block", "distance", "bearing"}
    assert (observed["kind"], observed["block"], observed["bearing"]) == ("tree_part", "oak_log", "front")
    assert 7 <= observed["distance"] <= 9
    del sample["terrain"]
    assert "terrain" not in focus_prompt(_decode(frame), 1)


@pytest.mark.parametrize("change", [
    {"kind": "unknown"}, {"block": "unknown"}, {"x": None}, {"z": False},
    {"y": -2000}, {"block": "air"}, {"block": "oak_log\n"},
    {"x": 30_000_001}, {"z": 30_000_001}, {"extra": "MOVE"},
])
def test_terrain_rejects_invalid_type_registry_and_range(change):
    frame, _ = terrain_frame(**change)
    with pytest.raises(MineflayerAdapterProtocolError):
        _decode(frame)


def test_terrain_is_one_correlated_probe_and_not_duplicated():
    frame, sample = terrain_frame()
    with pytest.raises(MineflayerAdapterProtocolError):
        _decode(frame | {"request_id": "other:after:0"})
    row = sample["terrain"][0]
    sample["terrain"].append(row | {"z": row["z"] - 1})
    with pytest.raises(MineflayerAdapterProtocolError):
        _decode(frame)
    sample["terrain"][1] = row | {"kind": "chest", "block": "chest"}
    with pytest.raises(MineflayerAdapterProtocolError):
        _decode(frame)
    sample["terrain"] = []
    with pytest.raises(MineflayerAdapterProtocolError):
        _decode(frame)


@pytest.mark.parametrize(("kind", "block", "delta"), [
    ("rise", "stone", 1), ("descent", "grass_block", -2),
    ("drop_opening", "cave_air", 0), ("water", "water", 0),
    ("water_edge", "water", 0), ("chest", "trapped_chest", 1),
    ("unclassified_block", "oak_fence", 1),
])
def test_positive_terrain_categories(kind, block, delta):
    frame, sample = terrain_frame()
    floor = math.floor(frame["snapshot"]["position"]["y"]) - 1
    sample["terrain"][0].update(kind=kind, block=block, y=floor + delta)
    assert _decode(frame).terrain[0].kind == kind


def test_terrain_rejects_cells_behind_and_outside_fan():
    frame, sample = terrain_frame()
    row = sample["terrain"][0]
    x, z = row["x"], row["z"]
    for dx, dz in ((0, 16), (7, 0), (-7, 0), (0, 4), (0, -6)):
        row.update(x=x + dx, z=z + dz)
        with pytest.raises(MineflayerAdapterProtocolError):
            _decode(frame)


def test_terrain_rejects_more_than_six_positive_rows():
    frame, sample = terrain_frame()
    sample["terrain"] *= 7
    with pytest.raises(MineflayerAdapterProtocolError):
        _decode(frame)


@pytest.mark.parametrize("look", [False, True])
def test_ordinary_object_observation_without_look_sample_is_unmodified(look):
    frame, _ = _probe()
    frame["kind"] = "move"
    del frame["request_id"]
    snapshot = frame["snapshot"]
    del snapshot["look_focus"]
    snapshot["observed_objects"] = dict(
        level="minecraft:overworld", epoch=1, drops=[],
        blocks=[dict(x=1, y=64, z=0, block="chest")],
    )
    decoded = parse_mineflayer_line(json.dumps(frame), look=look)
    assert decoded.snapshot.look_focus is None
    [chest] = decoded.snapshot.observed_objects.blocks
    assert chest.key == (1, 64, 0, "chest")

def test_generic_block_cells_share_shape_kind_but_remain_distinct():
    frame, sample = terrain_frame()
    row = sample["terrain"][0]
    row.update(kind="block", block="furnace")
    sample["terrain"].append(row | {"block": "crafting_table", "z": row["z"] - 1})
    view = _decode(frame)
    assert [r.block for r in view.terrain] == ["furnace", "crafting_table"]
    sample["terrain"][1] = sample["terrain"][1] | {"block": "furnace"}
    with pytest.raises(MineflayerAdapterProtocolError):
        _decode(frame)

@pytest.mark.parametrize("block", [[], {}])
def test_generic_block_malformed_name_is_protocol_rejection(block):
    frame, sample = terrain_frame()
    sample["terrain"][0].update(kind="block", block=block)
    with pytest.raises(MineflayerAdapterProtocolError):
        _decode(frame)
