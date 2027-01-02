"""Emergency SWIM effect evidence does not confuse input/release with air."""

import json
from dataclasses import replace

import pytest

from adapters.mineflayer.python_protocol import parse_mineflayer_line
from adapters.mineflayer.v02_effects import evidence
from test_mineflayer_process_session import observation_line


def frame(seq, *, oxygen, submerged, escape, y=64, x=1, actor=10):
    row = json.loads(observation_line())
    row.update(seq=seq, kind="probe", request_id="run:before" if seq == 2 else "run:after:0")
    row["snapshot"].update(
        oxygen_level=oxygen, footing=None, position=dict(x=x, y=y, z=2),
        actor=dict(entity_id=actor, spawn_seq=1),
        water_state=dict(submerged=submerged, in_water=True, grounded=False, escape=escape),
    )
    return parse_mineflayer_line(json.dumps(row), move="observed_steps")


@pytest.mark.parametrize(("oxygen", "submerged", "y", "x", "actor", "verified"), [
    (4, True, 65, 1, 10, False),  # a released upward input has not yet reached air
    (4, False, 65, 1, 10, True),
    (5.9, False, 65, 1, 10, True),
    (6, False, 65, 1, 10, False),
    (10.9, False, 65, 1, 10, False),
    (4, False, 64, 2, 10, True),  # genuinely observed lateral breathing escape
    (4, False, 64.05, 1, 10, True),  # crossing the breathing boundary can take very little movement
    (4, False, 64, 1, 10, True),  # independently observed breathable state, not causal displacement
    (4, False, 65, 1, 11, False),  # different body
    (4, False, 72, 1, 10, False),  # beyond the bounded movement envelope
    (11, False, 65, 1, 10, False),
    (None, False, 65, 1, 10, False),
])
def test_surface_without_a_route_requires_low_oxygen_and_independent_breathing(
    oxygen, submerged, y, x, actor, verified,
):
    before = frame(2, oxygen=oxygen, submerged=True, escape=None)
    after = frame(4, oxygen=4, submerged=submerged, escape=None, y=y, x=x, actor=actor)
    fact = evidence("SWIM", "surface", before, after, None, 3)
    assert (fact is not None) is verified


def test_air_evidence_is_later_and_same_native_session():
    before = frame(2, oxygen=4, submerged=True, escape=None)
    after = frame(4, oxygen=4, submerged=False, escape=None, y=65)
    assert evidence("SWIM", "surface", before, after, None, 4) is None
    assert evidence("SWIM", "surface", before, replace(after, session_id="other"), None, 3) is None
