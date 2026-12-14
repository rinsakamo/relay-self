"""CPU-only regression for explicit restart across a WorldBody disconnect."""

import asyncio
import sqlite3
from time import time_ns

import pytest

from relay_v02.perception import Frame, State
from relay_v02.plugins import MockBackend, Ref, SurvivalWorld
from relay_v02.runtime import start
from relay_v02.storage import create, restore
from test_v02_a2 import Trace, until
from test_v02_b1_stop import ControlledBackend


class DisconnectableBody(SurvivalWorld):
    async def observe(self):
        value = await super().observe()
        if value is None:
            raise ConnectionError("synthetic WorldBody EOF")
        return value


async def activate(root, backend, body):
    ready = asyncio.get_running_loop().create_future()
    stop = asyncio.Event()
    runtime = asyncio.create_task(start(root, backend, body, stop, ready.set_result))
    return stop, runtime, await asyncio.wait_for(ready, 2)


def test_disconnect_then_explicit_start_restores_checkpoint_and_rejects_old_session(tmp_path):
    async def case():
        root = tmp_path / "self"
        create(root, "同じ私", ["私は青い箱を覚えている。"])
        backend = ControlledBackend()
        body = DisconnectableBody(health=20)
        _, first, old = await activate(root, backend, body)

        await until(lambda: len(backend.requests) == 1)
        backend.requests[0].reply.set_result("A")
        await until(lambda: body.bread == 0 and not old.execution.runs)
        assert old.persistence.accept("save", False)["status"] == "ACCEPTED"
        await until(lambda: (old.persistence.last or {}).get("status") == "SUCCESS")
        checkpoint = restore(root)
        assert any(e["event_type"] == "RUN_ENDED" for e in checkpoint.continuity.history)
        old_ref = Ref(checkpoint.self_id, old.session_id, "old-run", "old-request")
        late_frame = Frame(
            checkpoint.self_id, old.session_id, 100, time_ns() // 1_000_000,
            (State("BodyHunger", 1), State("Inventory", 1, "bread")),
        )
        body.apple, body.hunger = 1, 7
        body.publish()
        await until(lambda: len(backend.requests) == 2)
        outstanding = backend.requests[1]
        body.frames.put_nowait(None)
        await asyncio.wait_for(outstanding.stop_requested.wait(), 2)
        outstanding.reply.set_result("A")
        outstanding.proof.set_result(True)
        with pytest.RaisesGroup(
            pytest.RaisesExc(ConnectionError, match="synthetic WorldBody EOF"),
            flatten_subgroups=True,
        ):
            await asyncio.wait_for(first, 2)
        assert not body.connected and not backend.connected
        assert body.apple == 1
        assert restore(root).generation == checkpoint.generation

        restarted_body = DisconnectableBody(health=20, hunger=8, bread=0, apple=1)
        trace = Trace("B")  # DEFER after observing the fresh body's apple.
        stop, second, new = await activate(root, trace, restarted_body)
        try:
            assert new.session_id != old.session_id
            assert new.individual.self_id == checkpoint.self_id
            assert new.individual.understanding == checkpoint.understanding
            assert new.individual.continuity.history[:-1] == checkpoint.continuity.history
            assert new.individual.continuity.history[-1]["session_id"] == new.session_id
            restarted_body.frames.put_nowait(late_frame)
            fresh_seq = restarted_body.publish()
            await asyncio.wait_for(new.perception.wait_through(fresh_seq), 2)
            assert new.perception.sequence == fresh_seq
            assert new.perception.get("BodyHunger").state.value == 8
            assert new.perception.get("Inventory", "bread").state.value == 0
            assert (await restarted_body.operate("EAT", "apple", old_ref)).reason == "STALE"
            await until(lambda: len(trace.prompts) == 1 and new.execution.defers == 1)
            assert trace.prompts[0]["current"]["hunger"] == 8
            assert trace.prompts[0]["options"]["A"]["skill"]["target"] == "apple"
            assert not new.execution.runs and restarted_body.apple == 1
        finally:
            stop.set()
            await asyncio.wait_for(second, 2)

    asyncio.run(case())


def test_unrestorable_self_does_not_connect_world_or_backend(tmp_path):
    class NeverBackend(MockBackend):
        async def connect(self):
            pytest.fail("connected Backend without a restorable Self")

    class NeverBody(SurvivalWorld):
        async def connect(self, self_id, session_id):
            pytest.fail("connected WorldBody without a restorable Self")

    root = tmp_path / "self"
    create(root, "同じ私", [])
    (root / "memory.sqlite3").unlink()
    with pytest.raises(sqlite3.OperationalError, match="unable to open database file"):
        asyncio.run(start(root, NeverBackend(), NeverBody(), asyncio.Event(), pytest.fail))
