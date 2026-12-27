"""A current food offer can requalify a conclusively unsent EAT, not an unknown effect."""
import asyncio
from dataclasses import replace

import pytest

from adapters.mineflayer.python_protocol import MineflayerObservation
from test_v02_a2 import until
from test_v02_b1_stop import events, started
from test_v02_b2_live_effects import records, setup
from test_v02_c_walk_native import WalkOnce


async def sample(session, child, quantity, repetitions=1):
    child.bread = quantity
    for _ in range(repetitions):
        child.emit("inventory")
        await session.perception.wait_through(child.seq)


@pytest.mark.parametrize("quantity", [1, 2])
def test_exact_native_food_preflight_loss_then_fresh_return_reoffers_once(
    tmp_path, monkeypatch, quantity,
):
    body, child = setup(tmp_path / "self", monkeypatch, "eat", ["EAT"])
    original = child.send_observe
    receive_original = child.receive
    first, hand_ok = True, True

    async def observe(key):
        nonlocal first
        if first and key.endswith(":before"):
            first = False
            # The correlated Native preflight proves the old target is gone.
            # No reservation or equip/consume RPC has happened at this boundary.
            child.bread = 0
        return await original(key)

    monkeypatch.setattr(child, "send_observe", observe)

    async def receive():
        row = await receive_original()
        if not hand_ok and isinstance(row, MineflayerObservation):
            return replace(row, snapshot=replace(row.snapshot, hand_ready=False))
        return row

    monkeypatch.setattr(child, "receive", receive)

    async def scenario():
        nonlocal hand_ok
        backend = WalkOnce()
        stop, worker, session = await started(tmp_path / "self", backend, body)
        try:
            await until(lambda: len(events(session, "RUN_ENDED")) == 1)
            ended, = events(session, "RUN_ENDED")
            assert (ended["skill_id"], ended["outcome"], ended["reason"]) == (
                "EAT", None, "STALE_TARGET",
            )
            assert ended["before"]["bread"] == 1 and ended["after"]["bread"] == 0
            assert ended["before_sequence"] < ended["after_sequence"]
            assert not body._hold and body.journal.ready()
            assert not child.sent and not records(body.journal)
            context = session.execution.cognition.context
            await sample(session, child, 0, 20)
            assert len(backend.decisions) == 1 and not context.presentable()
            assert not session.execution.pending.is_set()

            # Mere inventory restoration cannot authorize an unavailable hand.
            hand_ok = False
            await sample(session, child, quantity, 20)
            assert not context.presentable() and len(backend.decisions) == 1
            assert not session.execution.pending.is_set()
            assert not child.sent and not records(body.journal)

            hand_ok = True
            await sample(session, child, quantity)
            # The returned item and ready hand are fresh observations, not replay.
            await until(lambda: session.execution.defers == 1)
            assert len(backend.decisions) == 2
            picked = backend.decisions[1]["options"]["A"]
            assert picked["skill"]["skill_id"] == "EAT" and picked["skill"]["target"] == "bread"
            assert backend.decisions[1]["current"]["bread"] == quantity
            await sample(session, child, quantity, 20)
            assert len(backend.decisions) == 2 and not session.execution.pending.is_set()
            assert len(events(session, "RUN_ENDED")) == 1
            assert not child.sent and not records(body.journal) and body.journal.ready()
        finally:
            stop.set()
            await asyncio.wait_for(worker, 2)

    asyncio.run(scenario())


def test_uncertain_native_consumption_never_requalifies_from_same_stock_return(tmp_path, monkeypatch):
    body, child = setup(tmp_path / "self", monkeypatch, "eat-no-change", ["EAT"])

    async def scenario():
        backend = WalkOnce()
        stop, worker, session = await started(tmp_path / "self", backend, body)
        try:
            await until(lambda: len(events(session, "RUN_ENDED")) == 1)
            ended, = events(session, "RUN_ENDED")
            assert (ended["outcome"], ended["reason"]) == ("UNKNOWN", "HOLD")
            assert child.sent == ["equip", "consume"] and body._hold
            assert [row[2] for row in records(body.journal)] == ["PREPARED_UNRESOLVED"]
            context = session.execution.cognition.context
            await sample(session, child, 0, 20)
            assert not context.presentable()
            await sample(session, child, 1, 20)
            assert len(backend.decisions) == 1
            assert not context.presentable() and not session.execution.pending.is_set()
            assert child.sent == ["equip", "consume"]
            assert [row[2] for row in records(body.journal)] == ["PREPARED_UNRESOLVED"]
            assert not body.journal.ready()
        finally:
            stop.set()
            await asyncio.wait_for(worker, 2)

    asyncio.run(scenario())
