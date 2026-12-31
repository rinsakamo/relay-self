"""STOP ordering at the durable ATTACK reservation and the real JSONL writer."""

import asyncio
import json
from types import SimpleNamespace

import pytest

from adapters.mineflayer.process_session import MineflayerProcessSession
from test_v02_b1_stop import started
from test_v02_b2_counter_fixture import Choices, history, setup_counter, train
from test_v02_b2_live_effects import records, setup
from test_v02_b2_self_damage import enqueue


@pytest.mark.parametrize("stop_edge", ["prepared", "written"])
def test_reflex_attack_does_not_write_after_stopping(tmp_path, monkeypatch, stop_edge):
    root = tmp_path / "self"
    body, child = setup_counter(root, monkeypatch)

    async def run():
        backend = Choices()
        stop, worker, session = await started(root, backend, body, explore_regions=False)
        await train(session, child, backend)
        writes = []

        class Pipe:
            def write(self, payload):
                assert len(records(body.journal)) == 3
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
            assert ended["outcome"] is None
            assert [r[2] for r in records(body.journal)] == ["OBSERVED"] * 2
            assert body.journal.ready() and body.restart_safe
        else:
            assert ended["outcome"] == "UNKNOWN"
            assert [row[2] for row in records(body.journal)] == ["OBSERVED", "OBSERVED", "PREPARED_UNRESOLVED"]
            assert not body.journal.ready() and not body.restart_safe
            ((stopping, payload),) = writes
            assert not stopping and (payload["type"], payload["effect"]) == ("effect", "attack_entity")
            request = ended["request_id"]
            assert (payload["entity_id"], payload["seen_since"]) == (7, 1)
            assert payload["action_id"] == request + ":attack_entity"
            assert payload["witness"] == request + ":before"
            assert ended["reason"] == "CANCELLED_AFTER_DISPATCH"

    asyncio.run(run())


@pytest.mark.parametrize("edge", ["current", "before_probe", "reserved", "target_replaced", "busy", "hold"])
def test_normal_counterattack_adapter_checks_live_self_intent_and_exact_wal(tmp_path, monkeypatch, edge):
    """The ordinary Body ATTACK keeps its sole mutation and evidence contract."""
    from adapters.mineflayer import v02_effects

    root = tmp_path / "self"
    body, child = setup(root, monkeypatch, "hit", ["ATTACK"])

    async def run():
        stop, worker, session = await started(root, Choices(), body)
        seen = []
        intent_current = True
        original = v02_effects.joined_io

        async def after_reserve(fn, *args, **kwargs):
            nonlocal intent_current
            result = await original(fn, *args, **kwargs)
            if fn == body.journal.prepare_effect:
                if edge == "reserved":
                    intent_current = False
                elif edge == "target_replaced":
                    child.emit("entity_renewed")
                    await session.perception.wait_through(child.seq)
            return result

        monkeypatch.setattr(v02_effects, "joined_io", after_reserve)

        def guard():
            # The ordinary observation reader has published the same body
            # which Native admitted. The Self evaluates its own intent.
            row = body.channel.latest
            seen.append((row.seq, session.perception.body_sequence,
                         bool(records(body.journal))))
            return intent_current and not (
                edge == "before_probe" and row.kind == "probe"
                and row.request_id.endswith(":before")
            )

        try:
            await session.perception.wait_through(child.seq)
            assert body.channel.attack_mobs[7][2] == 1
            if edge == "busy":
                body._busy = True
            elif edge == "hold":
                body._hold = True
            receipt = await body.operate_counterattack("7:1", session.execution._ref(), guard)
            assert all(native == perceived for native, perceived, _ in seen)
            if edge == "current":
                assert receipt.reason == "OBSERVED_HIT"
                assert child.sent == ["attack"]
                assert any(reserved for _, _, reserved in seen)
                assert [row[:3] for row in records(body.journal)] == [("ATTACK", "7:1", "OBSERVED")]
            else:
                assert receipt.reason == {"busy": "BUSY", "hold": "HOLD"}.get(edge, "STALE_TARGET")
                assert child.sent == [] and not records(body.journal)
                if edge == "reserved":
                    assert any(reserved for _, _, reserved in seen)
                if edge == "before_probe":
                    assert child.probes and not any(reserved for _, _, reserved in seen)
            assert body.journal.ready()
            assert len(child.readers) == 1
        finally:
            # Only the fixture's deliberately imposed admission states are
            # released here. The real Body never clears these automatically.
            if edge == "busy":
                body._busy = False
            elif edge == "hold":
                body._hold = False
            stop.set()
            await asyncio.wait_for(worker, 3)

    asyncio.run(run())
