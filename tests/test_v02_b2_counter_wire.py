"""STOP ordering at the durable ATTACK reservation and the real JSONL writer."""

import asyncio
import json
from types import SimpleNamespace

import pytest

from adapters.mineflayer.process_session import MineflayerProcessSession
from relay_v02.runtime import start
from test_v02_b1_stop import started
from test_v02_b2_counter_fixture import NORMAL_FIXTURE_HP, Choices, history
from test_v02_b2_live_effects import records, setup
from test_v02_b2_self_damage import enqueue


@pytest.mark.parametrize("stop_edge", ["prepared", "written"])
def test_reflex_attack_does_not_write_after_stopping(tmp_path, monkeypatch, stop_edge):
    root = tmp_path / "self"
    body, child = setup(root, monkeypatch, "hit", ["ATTACK"])

    async def run():
        stop, worker, session = await started(
            root, Choices(), body, dev_counter_min_health=NORMAL_FIXTURE_HP
        )
        writes = []

        class Pipe:
            def write(self, payload):
                assert len(records(body.journal)) == 1
                assert not body.journal.ready()
                writes.append((stop.is_set(), json.loads(payload)))
                if stop_edge == "written":
                    stop.set()

            async def drain(self):
                pass

        native = MineflayerProcessSession(SimpleNamespace(stdin=Pipe(), stdout=True, returncode=None))
        child.send_attack_entity = native.send_attack_entity
        to_thread = asyncio.to_thread

        async def stop_at_prepare(fn, *args, **kwargs):
            if stop_edge == "prepared" and fn == body.journal.prepare_effect:
                # joined_io restores the sender before the Runtime stop waiter.
                # SQLite must already have committed when the stop token is set.
                asyncio.current_task().add_done_callback(
                    lambda done: stop.set() if not done.exception() else None
                )
            return await to_thread(fn, *args, **kwargs)

        monkeypatch.setattr(asyncio, "to_thread", stop_at_prepare)
        try:
            await session.perception.wait_through(child.seq)
            enqueue(child)
            await asyncio.wait_for(worker, 2)
        finally:
            stop.set()
            await asyncio.wait_for(worker, 2)
        (ended,) = history(session.individual.continuity, "RUN_ENDED")
        if stop_edge == "prepared":
            # The actual stdin writer was never reached, so there is no
            # physical operation to settle. Release only its exact reservation.
            assert not writes and ended["reason"] == "STOPPING_BEFORE_START"
            assert ended["outcome"] is None and not records(body.journal)
            assert body.journal.ready() and body.restart_safe
        else:
            assert ended["outcome"] == "UNKNOWN"
            assert [row[2] for row in records(body.journal)] == ["PREPARED_UNRESOLVED"]
            assert not body.journal.ready() and not body.restart_safe
            ((stopping, payload),) = writes
            assert not stopping and (payload["type"], payload["effect"]) == ("effect", "attack_entity")
            request = ended["request_id"]
            assert (payload["entity_id"], payload["seen_since"]) == (7, 1)
            assert payload["action_id"] == request + ":attack_entity"
            assert payload["witness"] == request + ":before"
            assert ended["reason"] == "CANCELLED_AFTER_DISPATCH"

    asyncio.run(run())


def test_missing_boundary_cannot_register_counter(tmp_path, monkeypatch):
    root = tmp_path / "self"
    body, child = setup(root, monkeypatch, "hit", ["ATTACK"])
    body.bind_dev_attack_stop = None
    with pytest.raises(ValueError, match="ATTACK stop boundary"):
        asyncio.run(
            start(root, Choices(), body, asyncio.Event(), pytest.fail,
                  dev_counter_min_health=NORMAL_FIXTURE_HP)
        )
    assert child.process_returncode == 0 and not child.probes
    assert not child.sent and not records(body.journal)
