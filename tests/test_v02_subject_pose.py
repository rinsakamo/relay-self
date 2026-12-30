"""Relative appraisal uses only positive, scoped exact snapshot facts."""
from dataclasses import replace
from types import SimpleNamespace

import pytest

from adapters.mineflayer.python_protocol import MineflayerPosition
from adapters.mineflayer.v02_live import _nearby_subjects, _subject_pose
from relay_v02.observations import EnvironmentCell, ObservedBlock, ObservedObjects
from relay_v02.perception import DamageEvent, Perception, State
from test_v02_nearby_subjects import fact, frame, row

SCOPE = ("overworld", 4)
ORIGIN = (0.25, 64.125, -0.125)


def test_exact_snapshot_pose_preserves_subcell_position_and_current_world_identity():
    r = row((fact(x=2),))
    r = replace(r, snapshot=replace(
        r.snapshot, position=MineflayerPosition(*ORIGIN),
        nearby_entities=(), nearby_entities_coverage=replace(
            r.snapshot.nearby_entities_coverage, candidate_count=0),
        observed_objects=ObservedObjects(*SCOPE, (ObservedBlock(0, 64, 1, "oak_log"),), ()),
    ))
    assert _subject_pose(r, _nearby_subjects(r)) == (ORIGIN, SCOPE)
    r = replace(r, snapshot=replace(r.snapshot, nearby_ready=False))
    assert _subject_pose(r, _nearby_subjects(r)) == (ORIGIN, SCOPE)
    assert _nearby_subjects(r) == ((), False, 16)
    foreign = replace(r, snapshot=replace(r.snapshot, actor=None, observed_objects=None))
    assert _subject_pose(foreign, _nearby_subjects(foreign)) == (None, None)


def test_missing_or_conflicting_snapshot_scope_is_not_motion_observation():
    r = row()
    assert _subject_pose(r, _nearby_subjects(r)) == (None, None)
    # The complete Native message already rejects this contradiction; probe
    # the helper directly to ensure it also yields no derived pose.
    r = SimpleNamespace(seq=r.seq, snapshot=replace(
        r.snapshot, observed_objects=ObservedObjects(*SCOPE, (ObservedBlock(0, 64, 1, "oak_log"),), ()),
        environment_cells=(EnvironmentCell("overworld", 5, 0, 64, 0, "air"),)
    ))
    assert _subject_pose(r, _nearby_subjects(r)) == (None, None)


def test_legacy_and_new_body_frame_pose_and_damage_boundary():
    p = Perception("self", "session")
    old = frame((), True, 16)
    assert p.receive(old)
    current = replace(frame((), True, 16, seq=3), subject_origin=ORIGIN, subject_scope=SCOPE,
                      percepts=(State("BodyHealth", 20), State("PositionX", 0), State("PositionY", 64), State("PositionZ", -1)))
    assert p.receive(current)
    assert p.body_frame.subject_origin == ORIGIN
    assert p.body_frame.subject_scope == SCOPE
    assert p.receive(frame(seq=4, damage=DamageEvent()))
    assert p.body_frame == current
    restored = replace(current, sequence=6, body_change="RESTORED",
                       subject_scope=("overworld", 5))
    assert p.receive(replace(frame(seq=5, change="DIED"), percepts=(State("BodyHealth", 0),)))
    assert p.receive(restored)
    assert p.body_frame.subject_scope == ("overworld", 5)


@pytest.mark.parametrize("overrides", [
    {"subject_scope": None},
    {"subject_origin": None},
    {"subject_scope": ("overworld", True)},
    {"subject_scope": ("", 1)},
    {"subject_origin": (float("nan"), 64, 0)},
    {"subject_origin": (True, 64, 0)},
    {"subject_origin": (0., 2049, 0)},
    {"subject_origin": (1., 64, -1), "percepts": (State("PositionX", 0),)},
    {"environment_cells": (EnvironmentCell("overworld", 5, 0, 64, 0, "air"),)},
    {"nearby_subjects": None, "nearby_subjects_complete": None, "nearby_subjects_range": None},
])
def test_malformed_pose_or_scope_is_rejected(overrides):
    p = Perception("self", "session")
    base = replace(frame((), True, 16), subject_origin=ORIGIN, subject_scope=SCOPE)
    with pytest.raises(ValueError, match="nearby subjects"):
        p.receive(replace(base, **overrides))
