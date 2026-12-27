"""Cancellation after independently observed, durably committed terminal results."""

import asyncio
import threading

import pytest

from adapters.mineflayer import v02_sleep
from adapters.mineflayer.process_session import MineflayerProcessSession
from adapters.mineflayer.v02_effects import EffectJournal
from adapters.mineflayer.v02_live import LiveBody
from relay_v02.plugins import MockBackend
from relay_v02.storage import create
from test_v02_a2 import until
from test_v02_b1_stop import events, started
from test_v02_b2_live_effects import records, setup
from test_v02_b2_move import rows
from test_v02_c_sleep import SETTINGS, SelectSleep, SleepChild


@pytest.mark.parametrize("operation", ["EAT", "SLEEP"])
@pytest.mark.parametrize("readback", [True, False])
def test_actual_execution_cancel_after_durable_effect(
    tmp_path,
    monkeypatch,
    operation,
    readback,
):
    async def scenario():
        root = tmp_path / "self"
        if operation == "SLEEP":
            journal = EffectJournal.create(root / "world.sqlite3", create(root, "fixture", []))
            child = SleepChild(journal, "natural")

            async def launch(*_a, **_kw):
                return child

            monkeypatch.setattr(MineflayerProcessSession, "launch", launch)
            monkeypatch.setattr(v02_sleep, "_SAMPLE_DELAY", 0.025)
            body = LiveBody(SETTINGS, journal=journal, operations=frozenset({"SLEEP"}))
            backend = SelectSleep()
            method = "_complete_effect"
        else:
            body, child = setup(root, monkeypatch, "eat", ["EAT"])
            journal = body.journal
            backend = MockBackend()
            method = "settle_effect"
        committed, release = threading.Event(), threading.Event()
        original = getattr(journal, method)

        def gated(*args, **kwargs):
            original(*args, **kwargs)
            committed.set()
            assert release.wait(3)

        monkeypatch.setattr(journal, method, gated)
        if not readback:
            monkeypatch.setattr(journal, "confirmed_effect", lambda *_a: False)
        stop, worker, session = await started(root, backend, body)
        try:
            assert await asyncio.to_thread(committed.wait, 2)
            assert records(journal)[0][2] == "OBSERVED" and journal.ready()
            run = next(iter(session.execution.runs.values()))
            # Simulate Action deadline/cancellation, not a different physical request.
            assert session.execution.cancel(run.ref.run_id)
            assert run.cancel_requested
            await asyncio.sleep(0.01)
            assert not run.task.done()
            release.set()
            await until(lambda: run.task.done())
            result = events(session, "RUN_ENDED")[0]
            assert child.sent == (["equip", "consume"] if operation == "EAT" else ["sleep"])
            if readback:
                assert not body._hold and result["outcome"] == "SUCCESS"
                assert result["reason"] == (
                    "OBSERVED_CONSUMPTION" if operation == "EAT" else "OBSERVED_SLEEP"
                )
            else:
                assert body._hold and result["outcome"] == "UNKNOWN"
        finally:
            release.set()
            stop.set()
            await asyncio.wait_for(worker, 3)

    asyncio.run(scenario())


@pytest.mark.parametrize("case", ["arrival", "false-arrival"])
def test_destination_runtime_cancel_after_settle_no_arrival_new_grant(tmp_path, monkeypatch, case):
    from test_v02_c_move_destination_runtime import configured
    from test_v02_c_walk_runtime import Trace

    async def scenario():
        root, journal, child, body = configured(tmp_path, monkeypatch, case)
        committed, release = threading.Event(), threading.Event()
        original = journal.settle

        def gated(*args, **kwargs):
            original(*args, **kwargs)
            committed.set()
            assert release.wait(3)

        monkeypatch.setattr(journal, "settle", gated)
        model = Trace(choose="MOVE")
        stop, worker, session = await started(root, model, body)
        try:
            assert await asyncio.to_thread(committed.wait, 3)
            assert rows(journal.path)[0][1] == "NATIVE_MOVE_SETTLED"
            assert child.sent == ["start", "stop"]
            run = next(iter(session.execution.runs.values()))
            model.choose = None
            assert session.execution.cancel(run.ref.run_id) and run.cancel_requested
            release.set()
            await until(lambda: run.task.done())
            result = events(session, "RUN_ENDED")[0]
            if case == "arrival":
                assert (result["outcome"], result["reason"]) == ("SUCCESS", "DESTINATION_ARRIVED")
            else:
                assert (result["outcome"], result["reason"]) == (
                    "UNKNOWN",
                    "DESTINATION_UNCONFIRMED",
                )
            assert not body._hold and journal.ready() and child.sent == ["start", "stop"]
            # Native closure is request-linked. The fixture may grant a new
            # route only after the exact prior :next response was accepted.
            assert len(child.next_reads) == 1
            assert child.next_reads[0][0].endswith(":part:0:next")
            assert child.next_reads[0][1:] == (child.source, child.target)
            seq = child.seq + 1
            child.site = child.offer(seq, destination=child.anchor | {"seq": seq, "z": 30})
            child.emit("move")
            await session.perception.wait_through(child.seq)
            assert session.perception.body_frame.walk is not None
            assert any(
                c.skill.operation == "MOVE"
                for c in session.execution.cognition.context.presentable()
            )
            print(
                "MOVE cancelled after durable STOP: exact linked :next, "
                + result["reason"]
                + ", fresh MOVE candidate"
            )
        finally:
            release.set()
            stop.set()
            await asyncio.wait_for(worker, 3)

    asyncio.run(scenario())


def test_repeat_cancel_after_linked_read_sent_late_reply_closes_drive(tmp_path, monkeypatch):
    from test_v02_c_move_destination_runtime import configured
    from test_v02_c_walk_runtime import Trace

    async def scenario():
        root, journal, child, body = configured(tmp_path, monkeypatch, "arrival")
        committed, release = threading.Event(), threading.Event()
        original = journal.settle

        def gated(*args, **kwargs):
            original(*args, **kwargs)
            committed.set()
            assert release.wait(3)

        monkeypatch.setattr(journal, "settle", gated)
        sent = asyncio.Event()
        delayed = []
        original_send = child.send_observe

        async def delay_next(key, **fields):
            if key.endswith(":part:0:next"):
                assert not delayed
                delayed.append((key, fields))
                sent.set()
                return
            await original_send(key, **fields)

        monkeypatch.setattr(child, "send_observe", delay_next)
        model = Trace(choose="MOVE")
        stop, worker, session = await started(root, model, body)
        try:
            assert await asyncio.to_thread(committed.wait, 3)
            run = next(iter(session.execution.runs.values()))
            model.choose = None
            assert session.execution.cancel(run.ref.run_id)
            release.set()
            await asyncio.wait_for(sent.wait(), 1)
            # An additional task cancellation (e.g. Action deadline)
            # after the read command is sent, not a second physical command.
            run.task.cancel()
            await until(lambda: run.task.done())
            result = events(session, "RUN_ENDED")[0]
            assert result["outcome"] == "UNKNOWN" and result["reason"] == "DESTINATION_UNCONFIRMED"
            assert child.sent == ["start", "stop"] and journal.ready() and not body._hold
            key, fields = delayed[0]
            assert key in body.channel._late_probes and not child.next_reads
            assert session.perception.body_frame.walk is None
            # Deliver the accepted linked request's late response; this
            # is the first processing of the read by the scripted Native.
            await original_send(key, **fields)
            await session.perception.wait_through(child.seq)
            assert key not in body.channel._late_probes and len(child.next_reads) == 1
            assert child.next_reads[0][1:] == (child.source, child.target)
            assert session.perception.body_frame.walk is None
            seq = child.seq + 1
            child.site = child.offer(seq, destination=child.anchor | {"seq": seq, "z": 30})
            child.emit("move")
            await session.perception.wait_through(child.seq)
            assert session.perception.body_frame.walk is not None
            assert not body._hold and child.sent == ["start", "stop"]
            print(
                "repeat-cancel late :next: UNKNOWN first, closure accepted once, fresh grant only afterwards"
            )
        finally:
            release.set()
            stop.set()
            await asyncio.wait_for(worker, 3)

    asyncio.run(scenario())
