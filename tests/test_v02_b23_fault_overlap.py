"""Offline qualification of B2/B3 interaction, not a live receipt for this tree."""

import asyncio

import pytest

from relay_v02.storage import exclusive, restore
from test_v02_b1_stop import started
from test_v02_b2_counter_fixture import history, setup_counter, train
from test_v02_b2_counter_runtime import LaterControlled, listening, pending_inference
from test_v02_b2_live_effects import records
from test_v02_b2_self_damage import enqueue


@pytest.mark.parametrize("gate", [":before", ":after:0"])
def test_reader_binding_fault_closes_live_counter_and_never_finishes_save(
    tmp_path, monkeypatch, gate
):
    root = tmp_path / "self"
    body, child = setup_counter(root, monkeypatch)

    async def case():
        backend = LaterControlled()
        reached, canceled = asyncio.Event(), asyncio.Event()
        probe, receive = child.send_observe, body.observe
        channel_fault = []
        before_tasks = asyncio.all_tasks()

        async def pause_at_cut(key):
            if key.endswith(gate):
                reached.set()
                try:
                    await asyncio.Event().wait()
                finally:
                    canceled.set()
            await probe(key)

        async def observed():
            try:
                return await receive()
            except ConnectionError:
                # Read this at the adapter boundary, not after close clears the channel.
                channel = body.channel
                channel_fault.append((channel.live, channel.actor, channel.latest, channel.mob))
                raise

        body.observe = observed
        stop, worker, session = await started(
            root, backend, body, confirmation=2, explore_regions=False
        )
        ref = None
        try:
            async with asyncio.timeout(8):
                await train(session, child, backend)
                ref = await pending_inference(session, child, backend)
                child.send_observe = pause_at_cut
                await session.perception.wait_through(enqueue(child).seq)
                await reached.wait()
                assert listening(session) and session.reflex.running is not None
                assert not worker.done()
                prior_sent = list(child.sent)
                prior_rows = records(body.journal)
                # Contradictory actor generation on the same transport, not an actual death.
                child.spawn_seq += 1
                child.birth = child.spawn_seq  # Structurally valid row, contradictory body identity.
                child.emit("move")
                await ref.stop_requested.wait()
                await canceled.wait()
                assert not listening(session) and channel_fault == [(False, None, None, None)]
                assert body.channel is not None and not body.channel.live
                assert ref.stop_calls == 1 and not worker.done()
                ref.reply.set_result("A")  # Stale answer cannot issue an ordinary action.
                ref.proof.set_result(True)
                with pytest.RaisesGroup(
                    pytest.RaisesExc(ConnectionError, match="unconfirmed Mineflayer body change"),
                    flatten_subgroups=True,
                ):
                    await worker
            assert child.sent == prior_sent == (["attack"] * (2 if gate == ":before" else 3))
            assert records(body.journal) == prior_rows
            assert [row[2] for row in prior_rows] == (
                ["OBSERVED", "OBSERVED"] if gate == ":before" else ["OBSERVED", "OBSERVED", "PREPARED_UNRESOLVED"]
            )
            assert len(child.readers) == 1 and len(backend.requests) == 1
            assert body.restart_safe is False and backend.restart_safe
            assert len(history(session.individual.continuity, "SELECTED", "Execution")) == 2
            ends = history(session.individual.continuity, "RUN_ENDED")
            assert [(x["outcome"], x["reason"]) for x in ends] == [
                (None, "STOPPING_BEFORE_START") if gate == ":before" else
                ("UNKNOWN", "CANCELLED_AFTER_DISPATCH")
            ]
            assert not session.reflex.running and not listening(session)
            assert child.process_returncode == -15 and asyncio.all_tasks() == before_tasks
            with exclusive(root):
                saved = restore(root)
                assert saved.generation == 1 and not saved.continuity.history
        finally:
            if not worker.done():
                if ref is not None and not ref.proof.done():
                    ref.proof.set_result(True)
                # Cancel the outer task only in a failing fixture, never convert it to PASS.
                worker.cancel()
                await asyncio.gather(worker, return_exceptions=True)
            assert not stop.is_set()  # Fault branch did not fake a graceful request.

    asyncio.run(case())
