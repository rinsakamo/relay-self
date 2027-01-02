"""Optional local surface evidence uses the existing correlated LOOK probe."""

import json
import math

import pytest

from adapters.mineflayer.python_protocol import (
    MineflayerAdapterProtocolError,
    parse_mineflayer_line,
)
from relay_v02.look import LookSurface, focus_prompt
from test_mineflayer_process_session import observation_line


def _probe():
    frame = json.loads(observation_line())
    frame.update(kind="probe", request_id="r:after:0")
    snapshot = frame["snapshot"]
    pos = snapshot["position"]
    snapshot.update(
        actor=dict(entity_id=1, spawn_seq=1),
        readiness=dict(hand=True, nearby=True),
    )
    surface = dict(
        block="stone", x=math.floor(pos["x"]), y=math.floor(pos["y"] + 1.62),
        z=math.floor(pos["z"] - 3), distance=3,
    )
    sample = dict(witness="r:before", entities=[], front_surface=surface)
    snapshot["look_focus"] = dict(level="minecraft:overworld", epoch=1, yaw=0, sample=sample)
    return frame, sample


def _decode(frame):
    return parse_mineflayer_line(json.dumps(frame), look=True).snapshot.look_focus


def test_surface_and_legacy_prompt():
    frame, sample = _probe()
    result = _decode(frame)
    assert result.front_surface == LookSurface(**sample["front_surface"])
    assert focus_prompt(result, 1) == {
        "sample_sequence": 1, "entities": [], "front_surface": {"block": "stone", "distance": 3},
    }
    del sample["front_surface"]
    assert focus_prompt(_decode(frame), 1) == {"sample_sequence": 1, "entities": []}


@pytest.mark.parametrize("mutation", [
    {"block": "unknown"}, {"block": "stone\nnew line"}, {"block": "air"},
    {"distance": 0}, {"distance": True}, {"distance": 6},
    {"z": 30_000_001}, {"x": None}, {"y": -2000},
    {"extra": "unexpected"},
])
def test_malformed_or_out_of_range_surface(mutation):
    frame, sample = _probe()
    sample["front_surface"].update(mutation)
    with pytest.raises(MineflayerAdapterProtocolError):
        _decode(frame)


def test_surface_must_be_correlated_with_probe_and_ray():
    frame, sample = _probe()
    with pytest.raises(MineflayerAdapterProtocolError):
        _decode(frame | {"request_id": "other:after:0"})
    sample["front_surface"]["x"] += 3
    with pytest.raises(MineflayerAdapterProtocolError):
        _decode(frame)



def test_focus_cannot_duplicate_a_recognized_normal_block():
    frame, sample = _probe()
    surface = sample["front_surface"]
    surface["block"] = "oak_log"
    frame["snapshot"]["observed_objects"] = {
        "level": "minecraft:overworld", "epoch": 1, "drops": [],
        "blocks": [{key: surface[key] for key in ("block", "x", "y", "z")}],
    }
    with pytest.raises(MineflayerAdapterProtocolError):
        _decode(frame)


def test_correlated_look_display_name_not_a_remote_grant():
    frame, sample = _probe()
    name = dict(domain="minecraft:1.21.8",kind="block",subject="stone",language="ja_jp",
                text="石",source="REGISTRY_LANGUAGE")
    frame["snapshot"]["display_names"] = [name]
    parsed = parse_mineflayer_line(json.dumps(frame), look=True)
    assert parsed.snapshot.display_names[0].subject == "stone"
    frame["snapshot"]["display_names"] = [dict(name,subject="diamond_block")]
    with pytest.raises(MineflayerAdapterProtocolError):
        _decode(frame)
    frame["snapshot"]["display_names"] = [name]
    del sample["front_surface"]
    with pytest.raises(MineflayerAdapterProtocolError):
        _decode(frame)
