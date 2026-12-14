"""Synthetic lifecycle witnesses; never issue a Mineflayer command."""

import json
from dataclasses import replace

import pytest

from adapters.mineflayer.python_protocol import (
    MineflayerAdapterErrorMessage,
    MineflayerConnectionEnd,
    parse_mineflayer_line,
)
from adapters.mineflayer.v02_body_epoch import BodyEpoch, BodyObservationFence, BodyPhase
from test_mineflayer_process_session import observation_line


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
