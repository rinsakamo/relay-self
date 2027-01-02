"""Independent acquisition evidence on the linked MOVE probe."""
import pytest

from adapters.mineflayer.python_protocol import MineflayerAdapterProtocolError
from relay_v02.walk import ItemCollection
from test_v02_destination_move_wire import parse, wire


def packet(**changes):
    row = wire(scope=2)
    row["snapshot"]["destination_status"] = {
        "target": "subject:7:5", "status": "TARGET_LOST",
        "cause": "TARGET_LOST",
        "collection": dict(entity_id=7, born_seq=5, item="stick", count=2) | changes,
    }
    return row


def test_typed_item_pickup_does_not_upgrade_arrival():
    status = parse(packet()).snapshot.destination_status
    assert status.collection == ItemCollection(7, 5, "stick", 2)
    assert status.status == "TARGET_LOST" and status.subject is None


@pytest.mark.parametrize("changes", [
    {"entity_id": 8}, {"born_seq": 6}, {"item": "unknown?"}, {"count": 0},
    {"count": 65}, {"count": True}, {"extra": 1},
])
def test_pickup_wire_rejects_unbound_or_invalid_proof(changes):
    with pytest.raises(MineflayerAdapterProtocolError):
        parse(packet(**changes))


def test_pickup_requires_exact_final_probe():
    row = packet()
    row["request_id"] = "run:watch:0"
    with pytest.raises(MineflayerAdapterProtocolError):
        parse(row)
    row["request_id"] = "run:next"
    row["snapshot"]["actor"]["spawn_seq"] = 6
    with pytest.raises(MineflayerAdapterProtocolError):
        parse(row)


def test_passive_collection_through_live_body_reader_preserves_cache(monkeypatch):
    import asyncio
    import json

    from adapters.mineflayer.python_protocol import MineflayerLaunchConfig
    from adapters.mineflayer.v02_live import LiveBody
    from relay_v02.perception import Perception
    from test_mineflayer_process_session import ShutdownProcess, started_line
    from test_v02_object_perception import envelope
    from test_v02_object_perception import wire as encode

    config = MineflayerLaunchConfig(port=25566, version="1.21.8", chat="receive")
    first = json.loads(started_line())
    first["config"].update(port=config.port, version=config.version, chat=config.chat)
    spawn = envelope(1, "spawn", item=None)
    sight = envelope(2)
    event = dict(type="item_collection", session_id="session-1", seq=4, fact={
        "collector_id": 1, "body_spawn": 1, "level": "minecraft:overworld", "epoch": 1,
        "collection": dict(entity_id=7, born_seq=1, item="apple", count=2),
    })
    wrong = {**event, "seq": 3, "fact": {**event["fact"], "collector_id": 99}}
    process = ShutdownProcess(list(map(encode, (first, spawn, sight, wrong, event))), 5)

    async def child(*args, **kwargs):
        return process

    monkeypatch.setattr(asyncio, "create_subprocess_exec", child)
    body = LiveBody(config, journal=None, operations=frozenset())
    p = Perception("s", "session")

    async def run():
        try:
            await body.connect(p.self_id, p.session_id)
            assert p.receive(await body.observe())
            previous = await body.observe()
            assert p.receive(previous)
            observed = await body.observe()
            assert observed.sequence == 4 and observed.percepts == ()
            assert observed.item_collection.collection == ItemCollection(7, 1, "apple", 2)
            assert p.receive(observed)
            assert p.body_frame is previous and p.body_sequence == 2 and p.sequence == 4
            assert not p.receive(observed)
        finally:
            await body.close()

    asyncio.run(run())
