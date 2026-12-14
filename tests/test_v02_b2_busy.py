"""One fresh ordinary choice on a witnessed native grant, not a BUSY retry."""

import asyncio

import pytest

from adapters.mineflayer.process_session import MineflayerProcessIOError
from adapters.mineflayer.python_protocol import MineflayerEntityHurt
from test_v02_a2 import until
from test_v02_b1_compact_select import Recording
from test_v02_b1_stop import events, started
from test_v02_b2_live_effects import records, setup


@pytest.mark.parametrize("end", ["settled", "gone", "replaced", "hold", "cancel"])
def test_busy_waits_for_a_current_grant_and_recompiles_after_settlement(
    tmp_path, monkeypatch, end
):
    root = tmp_path / "self"
    body, child = setup(root, monkeypatch, "eat", ["EAT", "ATTACK"])
    backend = Recording()
    gate = asyncio.Event()

    async def consume(key, *, witness):
        assert witness == child.probes[-1]
        child.sent.append("consume")
        await gate.wait()
        if end == "hold":
            raise MineflayerProcessIOError("scripted loss")
        child.ack(key, "consume_held")
        child.bread, child.food = 0, 15

    async def attack(key, *, witness, entity_id, seen_since):
        assert (entity_id, seen_since) == (child.npc, generation)
        assert witness == child.probes[-1]
        assert [row[2] for row in records(body.journal)] == [
            "OBSERVED", "PREPARED_UNRESOLVED"
        ]
        child.sent.append("attack")
        child.ack(key, "attack_entity")
        child.seq += 1
        child.inbox.put_nowait(
            MineflayerEntityHurt("native", child.seq, child.npc, 10, 10, witness)
        )
        child.npc = None

    generation = None
    child.send_consume_held, child.send_attack_entity = consume, attack

    async def case():
        nonlocal generation
        stop, worker, session = await started(root, backend, body)
        execution = session.execution
        try:
            await until(lambda: child.sent == ["equip", "consume"])
            child.npc = 7
            child.emit("entities")
            generation = child.seq
            await until(lambda: "ATTACK" in execution.busy)
            (denied,) = events(session, "RUN_ENDED")
            assert denied["reason"] == "BUSY" and denied["target"] == f"7:{generation}"
            assert not body.confirmed_available("ATTACK", session.perception.self_id, session.session_id)
            assert len(backend.inputs) == 2 and len(records(body.journal)) == 1
            if end in ("gone", "replaced"):
                child.npc = 9 if end == "replaced" else None
                child.emit("entities")
                generation = child.seq
                await session.perception.wait_through(child.seq)
            if end == "cancel":
                (owner,) = execution.runs
                assert execution.cancel(owner)
            else:
                gate.set()
            issued = end in ("settled", "replaced")
            await until(lambda: len(events(session, "RUN_ENDED")) == 2 + issued)
            child.emit("health")
            await session.perception.wait_through(child.seq)
            await asyncio.sleep(0)
            assert len(child.readers) == 1
            assert child.sent == ["equip", "consume"] + (["attack"] if issued else [])
            assert len(backend.inputs) == 2 + issued
            assert len(records(body.journal)) == 1 + issued
            if issued:
                last = events(session, "RUN_ENDED")[-1]
                assert last["reason"] == "OBSERVED_HIT" and last["run_id"] != denied["run_id"]
                target = 9 if end == "replaced" else 7
                assert last["target"] == f"{target}:{generation}"
                assert not execution.busy
            elif end == "gone":
                assert not execution.busy
            else:
                assert body._hold and "ATTACK" in execution.busy
                assert records(body.journal)[0][2] == "PREPARED_UNRESOLVED"
        finally:
            gate.set()
            stop.set()
            await asyncio.wait_for(worker, 2)
            assert not execution.busy

    asyncio.run(case())


def test_readback_after_busy_registration_checks_current_body_and_coalesces(tmp_path, monkeypatch):
    root = tmp_path / "self"
    body, child = setup(root, monkeypatch, "idle", ["EAT", "ATTACK"])

    async def case():
        stop, worker, session = await started(root, Recording(), body)
        try:
            p, execution = session.perception, session.execution
            await p.wait_through(child.seq)
            assert body.confirmed_available("EAT", p.self_id, p.session_id)
            assert not body.confirmed_available("EAT", p.self_id, "other")
            assert not body.confirmed_available("EAT", "other", p.session_id)
            assert not body.confirmed_available("MOVE", p.self_id, p.session_id)
            execution.pending.clear()
            # Holder settled between the BUSY receipt and registration.
            execution._watch_busy("EAT", p.sequence)
            assert execution.pending.is_set() and not execution.busy
            execution.pending.clear()
            execution._release_confirmed()
            assert not execution.pending.is_set()
            body.channel.invalidate()
            assert not body.confirmed_available("EAT", p.self_id, p.session_id)
            execution._watch_busy("EAT", p.sequence)
            assert not execution.pending.is_set() and "EAT" in execution.busy
            await execution.invalidate_body()
            assert not execution.busy
        finally:
            stop.set()
            await asyncio.wait_for(worker, 2)

    asyncio.run(case())
