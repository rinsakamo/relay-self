import json

import pytest

from adapters.mineflayer.python_protocol import (
    MineflayerAdapterProtocolError,
    MineflayerStreamDecoder,
)
from adapters.mineflayer.v02_return_evidence import native_probe_return
from relay_v02.minecraft_dev import configured_world
from test_v02_c1_life_view import CONFIG, header, observation

MODE = "paper_home_return_v1"
LEVEL = "minecraft:overworld"
OUTSIDE = dict(level=LEVEL, pad=[0, 64, 1], present=False, forward_clear=True)


def probe(seq, *, access=None, z=0.5, kind="probe", rid="run:before"):
    row = json.loads(observation(seq, bed=None, kind=kind))
    if kind == "probe":
        row["request_id"] = rid
    row["snapshot"].update(
        position=dict(x=0.5, y=64, z=z), readiness=dict(hand=False, nearby=True),
        time=dict(time_of_day=100, day=0, is_day=True),
    )
    row["life_view"]["home_access"] = access
    return json.dumps(row)


def test_native_probe_is_current_evidence_but_not_its_own_travel_calibration():
    cfg = CONFIG | {"minecraft_observe": CONFIG["minecraft_observe"] | {"life_view": MODE}}
    assert configured_world(cfg, "mock").native().argv("bridge")[-2:] == ("--life-view", MODE)
    with pytest.raises(ValueError, match="read-only"):
        configured_world(dict(world="minecraft_dev", minecraft_dev=cfg["minecraft_observe"]),
                         "llama_cpp")

    decoder = MineflayerStreamDecoder()
    started = json.loads(header())
    started["config"]["life_view"] = MODE
    decoder.decode(json.dumps(started))
    source = native_probe_return("owned-world", LEVEL, 1100, 100)

    for row in (
        probe(1, access=OUTSIDE | {"pad": [0, 64, 2]}),
        probe(1, access=OUTSIDE | {"present": True, "forward_clear": False}),
        probe(1, access=OUTSIDE, kind="forcedMove"),
        probe(1, access=OUTSIDE | {"forward_clear": 1}),
    ):
        with pytest.raises(MineflayerAdapterProtocolError):
            decoder.decode(row)

    before = decoder.decode(probe(1, access=OUTSIDE))
    fix = source.project(before, clock_current=True)
    assert fix is not None and fix.arrived is False and fix.return_margin is None
    assert before.request_id == "run:before"
    no_longer_observed = decoder.decode(probe(2, rid="run:after:0"))
    assert source.project(no_longer_observed, clock_current=True) is None
    after = decoder.decode(probe(3, z=1.1, rid="run:after:1",
                                 access=OUTSIDE | {"present": True, "forward_clear": False}))
    actual = source.project(after, clock_current=True)
    assert actual is not None and actual.arrived and actual.return_margin is None
    assert native_probe_return("owned-world", "minecraft:the_end", 1100, 100).project(
        after, clock_current=True,
    ) is None
