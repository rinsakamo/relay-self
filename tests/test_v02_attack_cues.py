"""Observable animation is not a hit, target, or action receipt."""
import asyncio
import json
from dataclasses import replace

import pytest

from adapters.mineflayer.python_protocol import (
    MineflayerAdapterProtocolError,
    MineflayerAttackCue,
    MineflayerObservation,
    parse_mineflayer_line,
)
from relay_v02.perception import AttackCue, Frame, Perception, State
from test_v02_b2_live_effects import records, setup


def wire(seq=8, **fields):
    return json.dumps(dict(type="attack_cue", session_id="native", seq=seq,
                           actor={"entity_id": 10, "spawn_seq": 1},
                           source_entity_id=7, source_seen_since=1, signal="SWING") | fields)


@pytest.mark.parametrize("fields", [
    {"source_entity_id": 10}, {"source_entity_id": None}, {"source_seen_since": 8},
    {"signal": "ATTACK"}, {"target": "self"}, {"actor": {"entity_id": 10, "spawn_seq": 2}},
    {"source_seen_since": True}, {"toward_self": 1}, {"toward_self": "true"},
])
def test_animation_wire_is_strict(fields):
    assert isinstance(parse_mineflayer_line(wire()), MineflayerAttackCue)
    with pytest.raises(MineflayerAdapterProtocolError):
        parse_mineflayer_line(wire(**fields))


@pytest.mark.parametrize("toward", [True, False, None])
def test_optional_facing_wire(toward):
    assert parse_mineflayer_line(wire(toward_self=toward)).toward_self is toward


def test_live_reader_cue_preserves_current_body_and_rejects_unknown_source(tmp_path, monkeypatch):
    body, child = setup(tmp_path / "self", monkeypatch, "hit", ["ATTACK"])
    p = Perception(body.journal.self_id, "session")
    original = child.receive

    async def receive():
        item = await original()
        if isinstance(item, MineflayerObservation):
            entities = tuple(replace(e, born_seq=1) for e in item.snapshot.nearby_entities)
            item = replace(item, snapshot=replace(item.snapshot, nearby_entities=entities))
        return item

    monkeypatch.setattr(child, "receive", receive)

    async def observe():
        frame = await asyncio.wait_for(body.observe(), 1)
        assert p.receive(frame)
        return frame

    def enqueue(**fields):
        child.seq += 1
        event = parse_mineflayer_line(wire(child.seq, **fields))
        child.inbox.put_nowait(event)
        return event

    async def case():
        await body.connect(p.self_id, p.session_id)
        try:
            for _ in range(3):
                await observe()
            prior = p.body_frame
            hp, threat = p.get("BodyHealth"), p.get("Threat")
            enqueue(source_entity_id=8)
            first = enqueue(toward_self=True)
            cue = await observe()
            assert cue.sequence == first.seq and cue.attack_cue == AttackCue(7, 1, toward_self=True)
            assert cue.damage is None and not cue.percepts
            assert p.body_frame is prior and p.get("BodyHealth") is hp and p.get("Threat") is threat
            assert not p.receive(cue)
            with pytest.raises((ValueError, AssertionError)):
                p.receive(Frame(p.self_id, p.session_id, cue.sequence+1, cue.observed_at,
                                (State("BodyHealth", 0),), attack_cue=cue.attack_cue))
            assert body.journal.ready() and not records(body.journal)
            assert not child.sent and not child.probes
        finally:
            await body.close()

    asyncio.run(case())
