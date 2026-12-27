"""Cancellation after independently observed, durably committed terminal results."""
import asyncio
import threading

import pytest

from adapters.mineflayer import v02_sleep
from adapters.mineflayer.process_session import MineflayerProcessSession
from adapters.mineflayer.v02_effects import EffectJournal
from adapters.mineflayer.v02_live import LiveBody
from adapters.mineflayer.v02_move import MoveJournal, issue_move_dev
from relay_v02.plugins import MockBackend
from relay_v02.storage import create
from test_v02_a2 import until
from test_v02_b1_stop import events, started
from test_v02_b2_live_effects import records, setup
from test_v02_b2_move import NATIVE, REF, Observer, rows
from test_v02_c_sleep import SETTINGS, SelectSleep, SleepChild


@pytest.mark.parametrize("operation", ["EAT", "SLEEP"])
@pytest.mark.parametrize("readback", [True, False])
def test_cancel_at_durable_observed_effect_preserves_only_valid_terminal(
    tmp_path, monkeypatch, operation, readback,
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
            run.task.cancel()
            await asyncio.sleep(0.01)
            run.task.cancel()
            assert not run.task.done()
            release.set()
            await until(lambda: run.task.done())
            result = events(session, "RUN_ENDED")[0]
            assert child.sent == (["equip", "consume"] if operation == "EAT" else ["sleep"])
            if readback:
                assert not body._hold and result["outcome"] == "SUCCESS"
                assert result["reason"] == ("OBSERVED_CONSUMPTION" if operation == "EAT" else "OBSERVED_SLEEP")
            else:
                assert body._hold and result["reason"] == "HOLD"
        finally:
            release.set()
            stop.set()
            await asyncio.wait_for(worker, 3)

    asyncio.run(scenario())


def test_move_settle_cancellation_returns_confirmed_stop_proof(tmp_path, monkeypatch):
    async def scenario():
        journal = MoveJournal.create(tmp_path / "move.sqlite3", REF.self_id)
        body = Observer(journal.path)
        committed, release = threading.Event(), threading.Event()
        original = journal.settle
        def gated(*args, **kwargs):
            original(*args, **kwargs)
            committed.set()
            assert release.wait(3)
        monkeypatch.setattr(journal, "settle", gated)
        task = asyncio.create_task(issue_move_dev(
            body, journal, REF, runtime_session=REF.session_id, native_session=NATIVE,
            control="forward",
        ))
        try:
            assert await asyncio.to_thread(committed.wait, 3)
            assert rows(journal.path)[0][1] == "NATIVE_MOVE_SETTLED"
            task.cancel()
            await asyncio.sleep(0.01)
            task.cancel()
            release.set()
            proof = await task
            assert proof.cancelled_after_settlement and proof.displacement == pytest.approx(0.25)
            assert journal.ready() and [e[0] for e in body.events].count("start") == 1
            assert [e[0] for e in body.events].count("stop") == 1
        finally:
            release.set()
            if not task.done():
                await task

    asyncio.run(scenario())
