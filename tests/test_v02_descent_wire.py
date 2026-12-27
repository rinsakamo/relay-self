"""Intentional descent is typed and bound to the current observed landing."""
import math

import pytest

from adapters.mineflayer.python_protocol import MineflayerAdapterProtocolError
from relay_v02.walk import WalkDestination, valid_walk_destination
from test_v02_walking_protocol import decode, observation


def frame():
    row = observation()
    p = row["snapshot"]["position"]
    x, y, z = (math.floor(p[c]) for c in "xyz")
    p["y"] = y
    drop = dict(seq=4, x=x+1, y=y-6, z=z, source="nearby", kind="descent", drop_height=6)
    row["snapshot"]["footing"]["walk"].update(
        observed=None, fixed_destinations=[drop], frontiers=[],
    )
    return row


def test_explicit_descent_current_landing_is_typed_and_exact():
    row = frame()
    dest, = decode(row).walk.fixed_destinations
    assert dest.kind == "descent" and dest.drop_height == 6
    assert dest.reached(dest.cell)
    assert not dest.reached((dest.x+1, dest.y, dest.z))


@pytest.mark.parametrize("change", [
    {"drop_height": 7}, {"drop_height": 3}, {"drop_height": 17}, {"drop_height": None},
    {"source": "look"}, {"kind": "stone"}, {"x": 123456},
])
def test_descent_malformed_or_mismatched_witness_cannot_authorize(change):
    row = frame()
    row["snapshot"]["footing"]["walk"]["fixed_destinations"][0].update(change)
    with pytest.raises(MineflayerAdapterProtocolError):
        decode(row)


def test_descent_not_a_tracked_target():
    assert not valid_walk_destination(WalkDestination(1, 1, 58, 0, "nearby", "descent"))
