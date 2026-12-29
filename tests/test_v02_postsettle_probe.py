"""After durable STOP/pose settlement, a read loss is not motion uncertainty."""
import asyncio

import pytest

from adapters.mineflayer import v02_live
from adapters.mineflayer.v02_move import MoveHold
from test_v02_a2 import until
from test_v02_b1_stop import events, started
from test_v02_b2_move import rows
from test_v02_c_move_destination_runtime import configured
from test_v02_c_walk_native import WalkOnce


@pytest.mark.parametrize("late", ["same", "wrong-target", "missing"])
def test_postsettle_timeout_retires_only_old_grant(tmp_path, monkeypatch, late):
    async def run():
        root, journal, child, body = configured(tmp_path, monkeypatch, "arrival")
        original = child.send_observe
        missed = []
        # This fault case deliberately drops the read-only :next reply.
        monkeypatch.setattr(v02_live, "_NEXT_PROBE_SECONDS", 0.15)

        async def delay(key, **kwargs):
            if key.endswith(":next"):
                missed.append((key, kwargs))
                return
            await original(key, **kwargs)

        monkeypatch.setattr(child, "send_observe", delay)
        backend = WalkOnce()
        stop, worker, session = await started(root, backend, body)
        try:
            await until(lambda: bool(events(session, "RUN_ENDED")))
            assert child.sent == ["start", "stop"] and len(missed) == 1
            assert rows(journal.path)[0][1] == "NATIVE_MOVE_SETTLED" and journal.ready()
            assert body.channel.live and not body._hold
            result, = events(session, "RUN_ENDED")
            assert (result["outcome"], result["reason"]) == ("UNKNOWN", "DESTINATION_UNCONFIRMED")
            assert body.confirmed_available("LOOK", *body._identity)
            assert session.perception.body_frame.walk is None

            # The old source is not resurrected by a new sample.
            child.site = child.offer(child.source)
            child.emit("move")
            await session.perception.wait_through(child.seq)
            assert session.perception.body_frame.walk is None
            child.site = None

            key, kwargs = missed[0]
            if late == "wrong-target":
                child.terminal_status = dict(target="place:2:0:64:8", status="UNKNOWN")
                child.emit("probe", key)
                with pytest.raises(ExceptionGroup) as fault:
                    await asyncio.wait_for(worker, 3)
                assert fault.value.subgroup(MoveHold) is not None
                assert not body.channel.live and child.sent == ["start", "stop"]
                assert journal.ready()
                return
            if late == "same":
                await original(key, **kwargs)
                await session.perception.wait_through(child.seq)
                assert not body.channel._late_probes
                assert session.perception.body_frame.walk is None

            # A distinct, genuinely new and unissued source can be perceived.
            child.anchor = dict(seq=child.seq + 1, x=0, y=64, z=8, source="look", kind="horse")
            child.target = f"place:{child.anchor['seq']}:0:64:8"
            child.site = child.offer(child.seq + 1)
            child.emit("move")
            await session.perception.wait_through(child.seq)
            assert body.channel.live and journal.ready() and not body._hold
            assert body.confirmed_available("MOVE", *body._identity)
            assert session.perception.body_frame.walk is not None
            assert session.perception.body_frame.walk.destination.target == child.target
            # WalkOnce defers subsequent decisions; the test never forces a replay.
            assert child.sent == ["start", "stop"]
        finally:
            stop.set()
            if not worker.done():
                await asyncio.wait_for(worker, 3)

    asyncio.run(run())


def test_cancel_only_read_after_durable_stop_does_not_hold(tmp_path, monkeypatch):
    async def run():
        root, journal, child, body = configured(tmp_path, monkeypatch, "arrival")
        original = child.send_observe
        sent_next = asyncio.Event()
        missed = []

        async def delay(key, **kwargs):
            if key.endswith(":next"):
                assert journal.ready()
                missed.append((key, kwargs))
                sent_next.set()
                return
            await original(key, **kwargs)

        monkeypatch.setattr(child, "send_observe", delay)
        stop, worker, session = await started(root, WalkOnce(), body)
        try:
            await asyncio.wait_for(sent_next.wait(), 2)
            run_id, = tuple(session.execution.runs)
            assert session.execution.cancel(run_id)
            await until(lambda: bool(events(session, "RUN_ENDED")))
            assert rows(journal.path)[0][1] == "NATIVE_MOVE_SETTLED"
            assert child.sent == ["start", "stop"] and journal.ready()
            assert not body._hold and body.channel.live
            result, = events(session, "RUN_ENDED")
            assert result["outcome"] == "UNKNOWN" and result["reason"] == "DESTINATION_UNCONFIRMED"
            key, kwargs = missed[0]
            await original(key, **kwargs)
            await session.perception.wait_through(child.seq)
            assert not body.channel._late_probes and body.confirmed_available("LOOK", *body._identity)
            assert child.sent == ["start", "stop"]
        finally:
            stop.set()
            await asyncio.wait_for(worker, 3)

    asyncio.run(run())
