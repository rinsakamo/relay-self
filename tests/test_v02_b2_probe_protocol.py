"""Keeps original native probe identity separate from passive observations and effects."""

import asyncio
import json

import pytest

from adapters.mineflayer.process_session import MineflayerProcessSession
from adapters.mineflayer.python_protocol import (
    MineflayerAdapterProtocolError,
    MineflayerStreamDecoder,
    encode_observe,
)
from test_mineflayer_process_session import FakeProcess, observation_line, started_line


@pytest.mark.parametrize("invalid", ["", ".bad", "bad\n", "全角", "a" * 129, True])
def test_encode_probe_rejects_invalid_request_identity(invalid):
    with pytest.raises(MineflayerAdapterProtocolError, match="request_id"):
        encode_observe(invalid)


def test_probe_readback_is_correlated_only_on_native_probe():
    decoder = MineflayerStreamDecoder()
    decoder.decode(started_line().decode())
    received = json.loads(observation_line())
    received.update(kind="probe", request_id="MOVE-1:stop.probe")
    assert decoder.decode(json.dumps(received)).request_id == "MOVE-1:stop.probe"
    received.update(kind="health", seq=2)
    with pytest.raises(MineflayerAdapterProtocolError, match="only supported on probe"):
        decoder.decode(json.dumps(received))
    received.update(kind="probe", request_id=None)
    with pytest.raises(MineflayerAdapterProtocolError, match="request_id"):
        decoder.decode(json.dumps(received))


def test_child_transport_keeps_uncorrelated_probe_compatible_and_sends_no_effects():
    process = FakeProcess([])
    session = MineflayerProcessSession(process)

    async def case():
        await session.send_observe()
        await session.send_observe("MOVE:stopped-readback")

    asyncio.run(case())
    assert [json.loads(line) for line in process.stdin.writes] == [
        {"type": "observe"}, {"type": "observe", "request_id": "MOVE:stopped-readback"}
    ]


def test_missing_readiness_is_not_authority_and_partial_or_coerced_flags_are_rejected():
    from adapters.mineflayer.python_protocol import parse_mineflayer_line

    row = json.loads(observation_line())
    old = parse_mineflayer_line(json.dumps(row)).snapshot
    assert not old.hand_ready and not old.nearby_ready
    for value in [
        None,
        {},
        {"hand": True},
        {"hand": 1, "nearby": True},
        {"hand": True, "nearby": None},
        {"hand": True, "nearby": False, "extra": True},
    ]:
        row["snapshot"]["readiness"] = value
        with pytest.raises(MineflayerAdapterProtocolError):
            parse_mineflayer_line(json.dumps(row))


def test_actor_and_checked_hurt_are_optional_but_strict_native_envelopes():
    from adapters.mineflayer.python_protocol import parse_mineflayer_line

    row = json.loads(observation_line())
    row["snapshot"]["actor"] = {"entity_id": 10, "spawn_seq": 1}
    assert parse_mineflayer_line(json.dumps(row)).snapshot.actor.entity_id == 10
    for value in (None, {}, {"entity_id": 10, "spawn_seq": False}, {"entity_id": 10, "spawn_seq": 0}):
        row["snapshot"]["actor"] = value
        with pytest.raises(MineflayerAdapterProtocolError):
            parse_mineflayer_line(json.dumps(row))
    damage = dict(
        type="entity_hurt", session_id="native", seq=6,
        entity_id=7, actor_entity_id=10, source_entity_id=10, witness="op:before"
    )
    assert parse_mineflayer_line(json.dumps(damage)).witness == "op:before"
    for change in ({"witness": None}, {"witness": " "}, {"source_entity_id": 11}, {"entity_id": 10}):
        with pytest.raises(MineflayerAdapterProtocolError):
            parse_mineflayer_line(json.dumps({**damage, **change}))
