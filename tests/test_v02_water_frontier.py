"""Only independently observed surface routes admit fractional body poses."""
import json

import pytest

from adapters.mineflayer.python_protocol import OBSERVED_STEPS, parse_mineflayer_line
from adapters.mineflayer.v02_live import _Adjacent, _frontier_route
from relay_v02.walk import frontier_arrived, frontier_progress
from test_v02_b2_adjacent import incoming


def sight(seq=2, *, y=64.5, submerged=False, wet=True, route=True, frontiers=True, actor=10):
    site = dict(source_seq=2, dx=0, dz=1, issued=False,
                walk=dict(control="forward", observed=None))
    if route:
        site["walk"]["route_only"] = True
    if frontiers:
        site["walk"]["frontiers"] = [dict(control="forward", dx=0, dz=1)]
    row = incoming(seq, site=site)
    row["snapshot"]["position"]["y"] = y
    row["snapshot"]["actor"]["entity_id"] = actor
    row["snapshot"]["water_state"] = dict(in_water=wet, submerged=submerged,
                                          grounded=False, escape=None)
    return parse_mineflayer_line(json.dumps(row), move=OBSERVED_STEPS)


@pytest.mark.parametrize("surface,eligible", [
    ({}, True), ({"wet": None}, False), ({"wet": False}, False),
    ({"submerged": None}, False), ({"submerged": True}, False),
    ({"route": False}, False), ({"frontiers": False}, False),
    ({"y": 64, "wet": False, "route": False}, True),  # Land remains unchanged.
    ({"y": 64, "submerged": True}, False),
    ({"y": 64, "route": False}, False),
    ({"y": 64, "frontiers": False}, False),
])
def test_surface_fractional_wire_grant_requires_positive_scope(surface, eligible):
    row = sight(**surface)
    grant = _Adjacent(relative=True)
    assert (grant.project(row) is not None) is eligible
    if row.snapshot.water_state.in_water is True and (not eligible):
        assert _frontier_route(row, "frontier:2:forward:16") is None
    if eligible and surface.get("y") != 64:
        assert _frontier_route(row, "frontier:2:forward:16").surface
        assert _frontier_route(row, "frontier:2:left:16") is None
        assert _frontier_route(row, "frontier:1:forward:16") is None


@pytest.mark.parametrize("loss", [{"actor": 12}, {"wet": None}, {"submerged": True}, {"y": 64.751}, {"y": 65.0}])
def test_unissued_surface_grant_never_transfers_its_exact_pose_or_actor(loss):
    grant = _Adjacent(relative=True)
    assert grant.project(sight()) is not None
    assert grant.project(sight(3, **loss)) is None
    assert grant.project(sight(4)) is None  # Old source cannot rearm.


def test_fractional_horizontal_arrival_requires_positive_surface_fact():
    at = (.5, 64.5, 16.)
    assert not frontier_arrived(frontier_progress((.5, .5), (0., 1.), at))
    assert frontier_arrived(frontier_progress((.5, .5), (0., 1.), at, surface=True))
    for bad in ((.5, float("nan"), 16.), (.5, 64.5, 16.6), (.5, 2049., 16.)):
        assert not frontier_arrived(frontier_progress((.5, .5), (0., 1.), bad, surface=True))


def test_surface_grant_accepts_only_bounded_same_cell_vertical_float():
    grant = _Adjacent(relative=True)
    assert grant.project(sight()) is not None
    assert grant.project(sight(3, y=64.75)) is not None
    assert grant.project(sight(4, y=64.25)) is not None
    assert grant.project(sight(5, y=64.249)) is None
    assert grant.project(sight(6)) is None
