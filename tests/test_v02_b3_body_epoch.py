"""Synthetic lifecycle witnesses; never issue a Mineflayer command."""

import asyncio
import json
from dataclasses import replace

import pytest

from adapters.mineflayer.python_protocol import (
    MineflayerActor,
    MineflayerAdapterErrorMessage,
    MineflayerConnectionEnd,
    parse_mineflayer_line,
)
from adapters.mineflayer.v02_body_epoch import BodyEpoch, BodyObservationFence, BodyPhase
from test_mineflayer_process_session import observation_line
from test_v02_b4_native_chat import setup


def arrival(kind, sequence, *, health=12, session="session-1"):
    message = json.loads(observation_line())
    message.update(seq=sequence, kind=kind, session_id=session)
    message["snapshot"]["health"] = health
    return parse_mineflayer_line(json.dumps(message))


def test_authoritative_death_raw_respawn_then_synchronized_new_body():
    fence = BodyObservationFence("session-1")
    assert fence.observe(arrival("health", 1)) is None and fence.phase == BodyPhase.STARTING
    first = fence.observe(arrival("spawn", 2))
    assert first.epoch == BodyEpoch("session-1", 2)
    assert fence.observe(arrival("health", 3, health=0)) is None
    assert fence.phase == BodyPhase.LIVE  # zero health is not a lifecycle event
    assert fence.observe(arrival("death", 4, health=0)) is None
    assert fence.phase == BodyPhase.DEAD
    assert fence.observe(arrival("health", 5)) is None
    assert fence.observe(arrival("respawn", 6)) is None
    assert fence.phase == BodyPhase.RESYNC
    assert fence.observe(arrival("inventory", 7)) is None
    assert fence.observe(arrival("spawn", 99, session="another")) is None
    fresh = arrival("spawn", 8)
    snapshot = replace(fresh.snapshot, position=replace(fresh.snapshot.position, x=111))
    new = fence.observe(replace(fresh, snapshot=snapshot))
    assert new.epoch == BodyEpoch("session-1", 8) != first.epoch
    assert new.snapshot.position.x == 111 and fence.phase == BodyPhase.LIVE
    assert fence.observe(arrival("health", 5)) is None
    assert fence.observe(arrival("move", 9)).epoch == new.epoch


@pytest.mark.parametrize(
    "unconfirmed",
    [arrival("spawn", 3), arrival("respawn", 3), arrival("spawn", 4, health=0)],
)
def test_unconfirmed_replacement_latches_hold(unconfirmed):
    fence = BodyObservationFence("session-1")
    fence.observe(arrival("spawn", 1))
    if unconfirmed.kind == "spawn":
        fence.observe(arrival("death", 2, health=0))
        if unconfirmed.seq == 4:
            fence.observe(arrival("respawn", 3))
    assert fence.observe(unconfirmed) is None
    assert fence.phase == BodyPhase.HELD
    assert fence.observe(arrival("spawn", 5)) is None


@pytest.mark.parametrize(
    "fault, expected",
    [
        (MineflayerConnectionEnd("session-1", 4, "EOF"), BodyPhase.ENDED),
        (MineflayerAdapterErrorMessage("session-1", 4, "broken"), BodyPhase.HELD),
    ],
)
def test_terminal_or_adapter_failure_during_resync_does_not_reopen(fault, expected):
    fence = BodyObservationFence("session-1")
    fence.observe(arrival("spawn", 1))
    fence.observe(arrival("death", 2, health=0))
    fence.observe(arrival("respawn", 3))
    assert fence.observe(fault) is None
    assert fence.phase == expected
    assert fence.observe(arrival("spawn", 5)) is None
    assert fence.observe(arrival("spawn", 1, session="replacement")) is None
    new_session = BodyObservationFence("replacement")
    assert new_session.observe(arrival("spawn", 1, session="replacement")).epoch == BodyEpoch(
        "replacement", 1
    )


def bound(kind, seq, spawn, *, entity=42):
    frame = arrival(kind, seq, health=0 if kind == "death" else 18)
    actor = MineflayerActor(entity, spawn) if spawn is not None else None
    return replace(frame, snapshot=replace(frame.snapshot, actor=actor))


@pytest.mark.parametrize(
    "invalid",
    [
        bound("spawn", 1, 2),  # declared generation is not this packet
        bound("death", 2, 1, entity=43),
        bound("death", 2, None),
        bound("spawn", 4, 1),  # reused prior actor after a genuine death
        bound("spawn", 4, None),
        bound("spawn", 4, 4, entity=43),
        bound("death", 5, 1),  # newer wire sequence, older body
        bound("move", 5, 1),
        bound("inventory", 5, None),
    ],
)
def test_only_a_current_bound_actor_can_change_the_body(invalid):
    fence = BodyObservationFence("session-1")
    for row in (bound("spawn", 1, 1), bound("death", 2, 1),
                arrival("respawn", 3), bound("spawn", 4, 4)):
        if row.seq == invalid.seq:
            break
        fence.observe(row)
    assert fence.observe(invalid) is None
    assert fence.phase is BodyPhase.HELD
    assert fence.observe(bound("spawn", 6, 6)) is None


def test_scope_changes_only_at_a_new_connection():
    first = BodyObservationFence("session-1")
    first.observe(arrival("spawn", 1))  # historical, actorless
    first.observe(arrival("death", 2, health=0))
    first.observe(arrival("respawn", 3))
    assert first.observe(bound("spawn", 4, 4)) is None
    assert first.phase is BodyPhase.HELD

    other = BodyObservationFence("session-2")
    fresh = replace(bound("spawn", 1, 1), session_id="session-2")
    assert other.observe(fresh).epoch == BodyEpoch("session-2", 1)
    assert other.observe(bound("death", 2, 1)) is None
    assert other.phase is BodyPhase.LIVE


def test_rejected_actor_clears_the_live_channel_before_close(monkeypatch):
    async def case():
        body, child = setup(monkeypatch, "receive")
        try:
            assert not await body.connect("self", "runtime")
            await body.observe()
            assert body.channel.live
            child.spawn_seq = 2  # no matching spawn
            child.emit("move")
            with pytest.raises(ConnectionError, match="unconfirmed"):
                await body.observe()
            assert not body.channel.live and body.channel.latest is body.channel.actor is None
            assert not child.probes and not child.sent
        finally:
            await body.close()
        assert child.process_returncode == -15

    asyncio.run(case())
