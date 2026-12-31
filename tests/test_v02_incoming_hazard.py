import asyncio
from dataclasses import replace
from time import time_ns

import pytest

from adapters.mineflayer.python_protocol import (
    MineflayerActor,
    MineflayerAdapterProtocolError,
    MineflayerAttackCue,
)
from relay_v02.decision import COMBAT_GOAL, THREAT_GOAL
from relay_v02.perception import AttackCue, Frame, NearbySubject, State
from relay_v02.storage import create
from relay_v02.subject_appraisal import SubjectAppraisal
from test_v02_b1_stop import started
from test_v02_reflex_cue_runtime import DirectionalCueBody
from test_v02_reflex_evasion import AlwaysDefer


def body(seq=1, time=1000, *, projectile=True, distance=4., scope=1, rows=True):
    return Frame("self", "session", seq, time, (State("BodyHealth", 20),),
                 nearby_subjects=(NearbySubject(7, 1, "object", (distance, 0., 0.), False, projectile),)
                 if rows else (), nearby_subjects_complete=True, nearby_subjects_range=16.,
                 subject_origin=(0., 64., 0.), subject_scope=("minecraft:overworld", scope))


def cue(seq=2, time=1010, *, signal="INCOMING_OBJECT", source=7):
    return Frame("self", "session", seq, time, (), attack_cue=AttackCue(source, 1, signal, True))


def test_incoming_object_only_transient_threat_not_combat_or_learned_harm():
    a = SubjectAppraisal(lambda kind, hint: hint)
    assert a.observe(body(), {"BodyHealth": 20}).danger_status == 0
    update = a.observe(cue(), {})
    assert update.danger_status == 1 and update.imminent and not update.damage
    assert a.incoming_only() and update.danger_subjects[0].projectile
    assert all(row["danger"] != "OBSERVED_HARM" for row in a.view())
    assert a.observe(body(3, 1050, distance=3.), {"BodyHealth": 20}).danger_status == 1
    assert a.observe(body(4, 2200, distance=3.), {"BodyHealth": 20}).danger_status == 0
    assert not a.incoming_only()


@pytest.mark.parametrize("mode", ["neutral-motion", "wrong-source", "not-projectile", "new-scope", "receding", "missing"])
def test_no_unqualified_or_persistent_incoming_risk(mode):
    a = SubjectAppraisal(lambda kind, hint: hint)
    a.observe(body(projectile=mode != "not-projectile"), {"BodyHealth": 20})
    update = a.observe(cue(signal="INCOMING_MOTION" if mode == "neutral-motion" else "INCOMING_OBJECT",
                           source=8 if mode == "wrong-source" else 7), {})
    if mode in {"neutral-motion", "wrong-source", "not-projectile"}:
        assert update.danger_status == 0
    else:
        assert update.danger_status == 1
        f = body(3, 1050, scope=2 if mode == "new-scope" else 1,
                 distance=6. if mode == "receding" else 4., rows=mode != "missing")
        assert a.observe(f, {"BodyHealth": 20}).danger_status == 0


def test_protocol_incoming_signal_requires_positive_direction():
    actor = MineflayerActor(1, 1)
    valid = MineflayerAttackCue("n", 3, actor, 7, 2, "INCOMING_OBJECT", True)
    for changes in ({"toward_self": None}, {"toward_self": False}, {"source_entity_id": 1},
                    {"source_seen_since": 4}, {"signal": "GUESS"}):
        with pytest.raises(MineflayerAdapterProtocolError):
            replace(valid, **changes)

def test_actual_runtime_schema_only_retreat_for_incoming_projectile(tmp_path):
    async def scenario():
        world = DirectionalCueBody()
        world.source = replace(world.source, kind="arrow", danger_hint=False, projectile=True)
        root = tmp_path / "self"
        create(root, "慎重。", [])
        stop, worker, session = await started(root, AlwaysDefer(), world)
        try:
            await session.perception.wait_through(world.publish())
            capability = session.execution.capability
            assert THREAT_GOAL not in capability.goals
            world.sequence += 1
            tick = time_ns() // 1_000_000
            occurrence = Frame(*world.identity, world.sequence, tick, (), attack_cue=AttackCue(
                world.source.entity_id, world.source.born_seq, "INCOMING_OBJECT", True))
            world.frames.put_nowait(occurrence)
            await session.perception.wait_through(occurrence.sequence)
            assert capability.exploration.danger_status == 1
            assert THREAT_GOAL in capability.goals and COMBAT_GOAL not in capability.goals
            world.source = replace(world.source, relative_position=(10., 0., 0.))
            await session.perception.wait_through(world.publish())
            assert capability.exploration.danger_status == 0
            assert THREAT_GOAL not in capability.goals and COMBAT_GOAL not in capability.goals
        finally:
            stop.set()
            await asyncio.wait_for(worker, 3)
    asyncio.run(scenario())
