"""Destination readback is typed, scope-bound and never a new action request."""

import asyncio
import json
from types import SimpleNamespace

import pytest

from adapters.mineflayer.python_protocol import (
    OBSERVED_STEPS,
    MineflayerAdapterProtocolError,
    MineflayerDestinationStatus,
    encode_observe,
    parse_mineflayer_line,
)
from adapters.mineflayer.v02_move import MoveHold
from adapters.mineflayer.v02_native import NativeChannel
from test_mineflayer_process_session import observation_line

TARGET = "place:5:1:64:-29"
ANCHOR = dict(seq=5, x=1, y=64, z=-29, source="look", kind="horse")


def wire(*, seq=10, kind="probe", key="run:next", scope=2):
    row = json.loads(observation_line())
    row.update(seq=seq, kind=kind, session_id="native")
    if key is not None:
        row.update(request_id=key)
    row["snapshot"].update(
        actor={"entity_id": 10, "spawn_seq": scope},
        readiness={"nearby": True, "hand": True}, footing=None,
    )
    return row


def parse(row, move=OBSERVED_STEPS, look=True):
    return parse_mineflayer_line(json.dumps(row), move=move, look=look)


def add_step(row, anchor=ANCHOR):
    row["snapshot"]["footing"] = dict(source_seq=8, dx=0, dz=-1, issued=False, walk={
        "control": "forward", "observed": dict(source="look", kind="horse"), "destination": anchor,
    })


def test_destination_walk_is_typed_optional_and_step_current():
    row = wire()
    add_step(row)
    dest = parse(row).snapshot.footing.walk.destination
    assert dest.target == TARGET and (dest.seq, dest.source, dest.kind) == (5, "look", "horse")
    for move, look in (("adjacent_once", True), (OBSERVED_STEPS, False)):
        with pytest.raises(MineflayerAdapterProtocolError):
            parse(row, move, look)
    row["snapshot"]["footing"]["walk"].pop("destination")
    assert parse(row, look=False).snapshot.footing.walk.destination is None


@pytest.mark.parametrize("changes", [
    {"seq": 1}, {"seq": 9}, {"seq": True}, {"z": -30_000_000},
    {"x": 1.25}, {"source": "model"}, {"kind": "Unknown"}, {"extra": 1},
])
def test_destination_first_reference_cannot_be_different_body_future_or_guessed(changes):
    row = wire()
    add_step(row, ANCHOR | changes)
    with pytest.raises(MineflayerAdapterProtocolError):
        parse(row)


@pytest.mark.parametrize("status", ["BLOCKED", "UNKNOWN", "INTERRUPTED", "ARRIVED"])
def test_terminal_status_only_on_correlated_next_probe(status):
    row = wire()
    row["snapshot"]["position"]["z"] = -27
    row["snapshot"]["destination_status"] = dict(target=TARGET, status=status)
    assert parse(row).snapshot.destination_status == MineflayerDestinationStatus(TARGET, status)
    for updates in (dict(kind="health", request_id=None), dict(request_id="run:before")):
        with pytest.raises(MineflayerAdapterProtocolError):
            parse(row | updates)
    with pytest.raises(MineflayerAdapterProtocolError):
        parse(row, move="off")
    if status == "ARRIVED":
        row["snapshot"]["position"]["z"] = -26
        with pytest.raises(MineflayerAdapterProtocolError, match="final probe"):
            parse(row)
        row["snapshot"]["position"]["z"] = -27
    add_step(row)
    with pytest.raises(MineflayerAdapterProtocolError, match="cannot confer"):
        parse(row)


def test_destination_observe_requires_settled_read_not_motion_or_arbitrary_coordinates():
    assert json.loads(encode_observe("run:next", settled_step=8, move=OBSERVED_STEPS, destination=TARGET)) == {
        "type": "observe", "request_id": "run:next", "settled_step": 8, "destination": TARGET,
    }
    for target in ([1, 64, -29], "place:01:1:64:-29", "place:5:-0:64:-29",
                   "place:9:1:64:-29", "place:5:1:64:-29\n"):
        with pytest.raises(MineflayerAdapterProtocolError):
            encode_observe("run:next", settled_step=8, move=OBSERVED_STEPS, destination=target)
    for key, settled, mode in (("run:next", None, OBSERVED_STEPS), ("run:before", 8, OBSERVED_STEPS),
                               ("run:next", 8, "adjacent_once")):
        with pytest.raises(MineflayerAdapterProtocolError):
            encode_observe(key, settled_step=settled, move=mode, destination=TARGET)


@pytest.mark.parametrize("other", (None, "place:5:2:64:-29"))
@pytest.mark.parametrize("terminal", (False, True))
def test_single_reader_checks_destination_belongs_to_the_live_request(other, terminal):
    async def scenario():
        queue = asyncio.Queue()
        sent = []

        async def send(key, **fields):
            sent.append((key, fields))

        child = SimpleNamespace(
            started=SimpleNamespace(session_id="native", seq=0), receive=queue.get, send_observe=send,
        )
        channel = NativeChannel(child)
        queue.put_nowait(parse(wire(seq=2, kind="spawn", key=None)))
        channel.accept(await channel.read())
        pending = asyncio.create_task(channel.probe(channel.epoch, "run:next", settled_step=8, destination=TARGET))
        await asyncio.sleep(0)
        row = wire()
        if terminal:
            row["snapshot"]["destination_status"] = dict(target=other or TARGET, status="BLOCKED")
        else:
            add_step(row, ANCHOR if other is None else ANCHOR | {"x": 2})
        queue.put_nowait(parse(row))
        if other is None:
            reply = await channel.read()
            channel.accept(reply)
            assert await pending is reply
        else:
            with pytest.raises(MoveHold, match="destination evidence"):
                await channel.read()
            with pytest.raises(MoveHold):
                await pending
            assert not channel.live
        assert sent == [("run:next", {"settled_step": 8, "destination": TARGET})]

    asyncio.run(scenario())


def test_tracked_terminal_proof_must_be_current_same_cell_nearby_and_final():
    row = wire()
    snapshot = row["snapshot"]
    # Original observation z=-29 no longer matters: same entity is now at z=2.
    snapshot["position"].update(x=1, y=64, z=1)
    subject = dict(entity_id=7, born_seq=3, x=1, y=64, z=2)
    snapshot["nearby_entities"] = [
        dict(id=7, name="horse", type="mob", distance=1, position=dict(x=1, y=64, z=2)),
    ]
    snapshot["nearby_entities_coverage"]["candidate_count"] = 1
    snapshot["destination_status"] = dict(target=TARGET, status="ARRIVED", subject=subject)
    assert parse(row).snapshot.destination_status.subject.cell == (1, 64, 2)
    with pytest.raises(MineflayerAdapterProtocolError):
        parse(row | {"request_id":"run:watch:1"})
    for invalid in (dict(z=3), dict(entity_id=8), dict(born_seq=6), dict(born_seq=True)):
        snapshot["destination_status"]["subject"] = subject | invalid
        with pytest.raises(MineflayerAdapterProtocolError):
            parse(row)
    snapshot["destination_status"] = dict(target=TARGET, status="TARGET_LOST")
    assert parse(row).snapshot.destination_status.status == "TARGET_LOST"


@pytest.mark.parametrize("cause", ["ENTITY_OCCUPIED", "DESCENT_ALIGNMENT"])
def test_diagnostics_are_bounded_correlated_and_never_a_step_grant(cause):
    row = wire()
    terminal = row["snapshot"]["destination_status"] = dict(
        target=TARGET, status="BLOCKED", cause=cause, next_walk="CANDIDATE",
    )
    assert parse(row).snapshot.destination_status == MineflayerDestinationStatus(
        TARGET, "BLOCKED", cause=cause, next_walk="CANDIDATE",
    )
    with pytest.raises(MineflayerAdapterProtocolError, match="final probe"):
        parse(row | {"request_id": "run:watch:0"})
    terminal.pop("next_walk")
    assert parse(row | {"request_id": "run:watch:0"}).snapshot.destination_status.cause == cause
    for bad in ("unexpected", 1, True, {}, [], None):
        for key in ("cause", "next_walk"):
            row["snapshot"]["destination_status"] = terminal | {key: bad}
            with pytest.raises(MineflayerAdapterProtocolError):
                parse(row)
    row["snapshot"]["destination_status"] = terminal | {"status": "ARRIVED"}
    with pytest.raises(MineflayerAdapterProtocolError):
        parse(row)
    row["snapshot"]["destination_status"] = terminal | {"next_walk": "CANDIDATE"}
    add_step(row)
    with pytest.raises(MineflayerAdapterProtocolError, match="cannot confer"):
        parse(row)



def test_frontier_final_reply_with_replaced_controlled_body_does_not_open_a_new_grant():
    async def scenario():
        queue = asyncio.Queue()
        async def send(_key, **_fields):
            pass
        child = SimpleNamespace(
            started=SimpleNamespace(session_id="native", seq=0), receive=queue.get, send_observe=send,
        )
        channel = NativeChannel(child)
        queue.put_nowait(parse(wire(seq=2, kind="spawn", key=None)))
        channel.accept(await channel.read())
        target = "frontier:5:16"
        pending = asyncio.create_task(
            channel.probe(channel.epoch, "run:next", settled_step=5, destination=target)
        )
        await asyncio.sleep(0)
        row = wire()
        row["snapshot"]["actor"]["entity_id"] = 11
        row["snapshot"]["destination_status"] = dict(
            target=target, status="BLOCKED", cause="SUPPORT", next_walk="CANDIDATE",
        )
        queue.put_nowait(parse(row))
        observed = await channel.read()
        with pytest.raises(MoveHold, match="controlled actor changed"):
            channel.accept(observed)
        with pytest.raises(MoveHold):
            await pending
        assert not channel.live and channel.latest is None
    asyncio.run(scenario())


def test_fixed_alternatives_are_current_bounded_exact_places_not_subject_or_issued_grants():
    home = dict(seq=8, x=4, y=64, z=2, source="nearby", kind="home")
    row = wire()
    add_step(row)
    walk = row["snapshot"]["footing"]["walk"]
    walk["fixed_destinations"] = [home]
    assert parse(row).snapshot.footing.walk.fixed_destinations[0].target == "place:8:4:64:2"
    for invalid in (
        [home, home], [home | {"seq": 9}], [home | {"seq": 1}],
        [home | {"subject": {"entity_id": 42, "born_seq": 4}}],
        [home | {"kind": "unknown"}], [home] * 9,
    ):
        walk["fixed_destinations"] = invalid
        with pytest.raises(MineflayerAdapterProtocolError):
            parse(row)
    walk["fixed_destinations"] = [home]
    row["snapshot"]["footing"]["issued"] = True
    with pytest.raises(MineflayerAdapterProtocolError):
        parse(row)
