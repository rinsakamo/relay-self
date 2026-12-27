"""The ordinary MOVE direction remains a strictly scoped native observation."""
import json
import math
from copy import deepcopy

import pytest

from adapters.mineflayer.python_protocol import (
    HOME_CORRIDOR,
    OBSERVED_STEPS,
    MineflayerAdapterProtocolError,
    MineflayerWalk,
    MineflayerWalkObservation,
    bind_witness,
    encode_set_control,
    parse_mineflayer_line,
)
from test_mineflayer_process_session import observation_line


def observation():
    row = json.loads(observation_line())
    row["seq"] = 5
    row["snapshot"].update(
        actor={"entity_id": 10, "spawn_seq": 1},
        readiness={"hand": True, "nearby": True},
        footing={
            "source_seq": 4, "dx": math.sqrt(0.5), "dz": -math.sqrt(0.5), "issued": False,
            "walk": {"control": "left", "observed": {"source": "look", "kind": "sheep"}},
        },
    )
    return row


def decode(row, move=OBSERVED_STEPS):
    return parse_mineflayer_line(json.dumps(row), move=move).snapshot.footing


def test_diagonal_walk_and_complete_nonempty_registry_are_not_legacy_footing():
    row = observation()
    row["snapshot"]["nearby_entities"].append(
        {"id": 11, "name": "sheep", "type": "animal", "distance": 1,
         "position": {"x": 2, "y": 64, "z": 2}}
    )
    row["snapshot"]["nearby_entities_coverage"]["candidate_count"] = 1
    footing = decode(row)
    assert footing.control == "left"
    assert footing.walk == MineflayerWalk("left", MineflayerWalkObservation("look", "sheep"))
    for mode in ("off", "adjacent_once", HOME_CORRIDOR):
        with pytest.raises(MineflayerAdapterProtocolError):
            decode(row, mode)
    original = row["snapshot"]["footing"]
    row["snapshot"]["footing"] = {
        k: v for k, v in (original | {"dx": 1, "dz": 0}).items() if k != "walk"
    }
    with pytest.raises(MineflayerAdapterProtocolError, match="unconfirmed adjacent footing"):
        decode(row)


@pytest.mark.parametrize("key,value", [
    ("dx", True), ("dx", float("inf")), ("dx", float("nan")), ("dx", 0),
    ("dz", 10**100), ("source_seq", 6), ("issued", 1),
    ("walk", None), ("walk", {"control": "sprint", "observed": None}),
    ("walk", {"control": "left", "observed": {"source": "guessed", "kind": "sheep"}}),
    ("walk", {"control": "left", "observed": {"source": "nearby", "kind": "Alice"}}),
    ("walk", {"control": "left", "observed": {"source": "nearby", "kind": "unknown"}}),
    ("walk", {"control": "left", "observed": None, "target": [0, 64, 1]}),
    ("leg", "leave"),
])
def test_malformed_walk_does_not_fall_back_to_a_legacy_grant(key, value):
    row = observation()
    row["snapshot"]["footing"][key] = value
    with pytest.raises(MineflayerAdapterProtocolError):
        decode(row)


def test_walk_stays_bound_to_current_actor_readiness_clock_and_coverage():
    row = observation()
    row["snapshot"]["footing"]["walk"]["observed"] = None
    assert decode(row).walk == MineflayerWalk("left", None)
    for change in (
        {"time": None}, {"actor": {"entity_id": 10, "spawn_seq": 5}},
        {"readiness": {"hand": True, "nearby": False}},
        {"nearby_entities_coverage": row["snapshot"]["nearby_entities_coverage"] | {"candidate_count": 1}},
    ):
        altered = deepcopy(row)
        altered["snapshot"].update(change)
        with pytest.raises(MineflayerAdapterProtocolError):
            decode(altered)


@pytest.mark.parametrize("control", ["left", "right", "back"])
def test_witnessed_direction_follows_negotiated_mode(control):
    command = encode_set_control("test:start", control=control, state=True, pulse_ms=200)
    if control == "back":
        assert json.loads(bind_witness(
            command, "test:before", remaining=1, step_seq=1, move=HOME_CORRIDOR,
        ))["control"] == "back"
    else:
        with pytest.raises(MineflayerAdapterProtocolError, match="invalid adjacent MOVE binding"):
            bind_witness(command, "test:before", remaining=1, step_seq=1, move=HOME_CORRIDOR)
    for mode in ("off", "adjacent_once"):
        with pytest.raises(MineflayerAdapterProtocolError, match="invalid adjacent MOVE binding"):
            bind_witness(command, "test:before", remaining=1, step_seq=1, move=mode)
    assert json.loads(bind_witness(
        command, "test:before", remaining=1, step_seq=1, move=OBSERVED_STEPS,
    ))["control"] == control
