"""Exact first-leg proof and typed Native no-effect denial through the real owner."""
import asyncio
from dataclasses import replace

import pytest

from adapters.mineflayer.python_protocol import (
    MineflayerAdapterProtocolError,
    MineflayerEffectResult,
    MineflayerEntityFact,
    MineflayerObservation,
)
from adapters.mineflayer.v02_live import LiveBody
from relay_v02.observations import ObservedDrop, ObservedObjects
from relay_v02.storage import prepare_world_classification
from relay_v02.walk import ApproachSubject, WalkDestination
from test_v02_a2 import until
from test_v02_b1_stop import events, started
from test_v02_b2_move import rows
from test_v02_c_move_destination_runtime import configured
from test_v02_destination_move_wire import ANCHOR, add_step, parse, wire
from test_v02_subject_move_requalification import MaterialModel

A = "a" * 64
B = "b" * 64


@pytest.mark.parametrize("key", ["x"*64, "a"*63, "A"*64, 123, [], {}])
def test_route_key_malformed_not_an_approach_proof(key):
    row = wire()
    add_step(row, ANCHOR | {"subject": {"entity_id": 37, "born_seq": 2}, "route_key": key})
    with pytest.raises(MineflayerAdapterProtocolError):
        parse(row)


def test_route_key_only_on_subject_and_preserved_as_exact_wire_fact():
    row = wire()
    add_step(row, ANCHOR | {"subject": {"entity_id": 37, "born_seq": 2}, "route_key": A})
    assert parse(row).snapshot.footing.walk.destination.route_key == A
    add_step(row, ANCHOR | {"route_key": A})
    with pytest.raises(MineflayerAdapterProtocolError):
        parse(row)


@pytest.mark.parametrize("reason", ["ROUTE_UNCONFIRMED", "SUBJECT_OBSERVATION_MISSING", "SUBJECT_REPLACED"])
def test_live_body_refusal_returns_exact_before_proof_and_retires_only_unissued_wal(tmp_path, monkeypatch, reason):
    async def scenario():
        root, journal, child, _ = configured(tmp_path, monkeypatch, "arrival", route_only=True)
        prepare_world_classification(root, "minecraft")
        spawn = child.inbox.get_nowait()
        child.inbox.get_nowait()
        child.inbox.put_nowait(spawn)
        ident, birth, z = 41, 1, 4
        receive = child.receive

        async def read():
            row = await receive()
            if not isinstance(row, MineflayerObservation):
                return row
            s = row.snapshot
            near = (MineflayerEntityFact(ident, "item", "other", abs(s.position.z - z),
                                        replace(s.position, z=z), born_seq=birth),)
            s = replace(s, food=20, inventory=(), hand_ready=True, nearby_entities=near,
                        nearby_entities_coverage=replace(s.nearby_entities_coverage, candidate_count=1),
                        observed_objects=ObservedObjects("minecraft:overworld", 1, (),
                                                         (ObservedDrop(ident, birth, "oak_log"),)))
            if s.footing and s.footing.walk and not s.footing.issued:
                key = B if (row.request_id or "").endswith(":before") else A
                dest = WalkDestination(row.seq, 0, 64, z, "nearby", "item",
                                       ApproachSubject(ident, birth), True, route_key=key)
                s = replace(s, footing=replace(s.footing, walk=replace(
                    s.footing.walk, destination=None, approaches=(dest,), route_only=True)))
            return replace(row, snapshot=s)

        monkeypatch.setattr(child, "receive", read)
        child.started.config = replace(child.started.config, gather="both")
        model = MaterialModel()

        async def reject(key, **kwargs):
            assert kwargs["destination"] == "subject:41:1"
            child.sent.append("start")
            model.choose = False
            child.seq += 1
            child.inbox.put_nowait(MineflayerEffectResult(
                "native", child.seq, key, "set_control", "rejected",
                "move_start_" + reason, "NOT_APPLIED",
            ))

        monkeypatch.setattr(child, "send_set_control", reject)
        child.site = child.offer(child.seq + 1)
        child.emit("move")
        body = LiveBody(child.started.config, journal=journal, operations=frozenset({"MOVE", "DIG", "ACQUIRE", "LOOK"}))
        stop, task, session = await started(root, model, body, explore_regions=True)
        try:
            await until(lambda: len(events(session, "RUN_ENDED")) == 1)
            result, = events(session, "RUN_ENDED")
            assert (result["outcome"], result["reason"]) == (None, reason)
            assert result["native_evidence"]["route_key"] == B
            assert result["move_attempt"]["route_key"] == B  # Before, not the prior A.
            assert child.sent == ["start"] and not rows(journal.path) and journal.ready()
            assert not body._hold
        finally:
            stop.set()
            await asyncio.wait_for(task, 3)
    asyncio.run(scenario())
