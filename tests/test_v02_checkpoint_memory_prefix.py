"""CPU-only actual Runtime save/backup during death with unresolved inference and delayed queue."""

import asyncio
import shutil
from threading import Event

import pytest

from relay_v02.backup import restore_bundle
from relay_v02.memory import Memory
from relay_v02.plugins import MockBackend, SurvivalWorld
from relay_v02.storage import create, restore
from test_v02_a2 import until
from test_v02_b1_stop import ControlledBackend, events, started
from test_v02_b3_runtime_respawn import transition
from tools.v02_stage_c import report


@pytest.mark.parametrize("delay", [False, True])
def test_checkpoint_death_pending_memory_and_l1(tmp_path, monkeypatch, delay):
    entered, release, restore_release = Event(), Event(), Event()
    original = Memory._store

    def delayed_write(self, event, scope=None):
        if delay and event["event_type"] == "BODY_DIED":
            entered.set()
            if not release.wait(10):
                raise TimeoutError("test never released")
        if delay and event["event_type"] == "BODY_RESTORED":
            if not restore_release.wait(10):
                raise TimeoutError("test never released subsequent event")
        return original(self, event, scope)

    monkeypatch.setattr(Memory, "_store", delayed_write)
    root, backups = tmp_path / "self", tmp_path / "backups"
    identity = create(root, "C3 fixture", [])

    async def case():
        model, body = ControlledBackend(), SurvivalWorld(health=20)
        stop, worker, s = await started(root, model, body, backup_options={"directory": backups})
        first = None
        try:
            await until(lambda: len(model.requests) == 1)
            first = model.requests[0]
            await s.perception.wait_through(transition(body, "DIED"))
            await asyncio.wait_for(first.stop_requested.wait(), 2)
            if delay:
                assert await asyncio.wait_for(asyncio.to_thread(entered.wait), 2)
            else:
                await until(
                    lambda: all(
                        s.memory.inspect(f"{s.session_id}:{e['event_id']}")
                        for e in s.individual.continuity.history
                        if e["event_type"] == "BODY_DIED"
                    )
                )
            assert s.persistence.accept("backup", False)["status"] == "ACCEPTED"
            if delay:
                await until(lambda: s.persistence.busy)
                assert s.persistence.last is None
                assert s.individual.generation == 1
                assert not backups.exists()
                # Ordinary observations still run while the memory prefix waits.
                body.hunger = 7
                await s.perception.wait_through(transition(body, "RESTORED"))
                release.set()
            await until(lambda: (s.persistence.last or {}).get("status") == "SUCCESS")
            # Both the actual snapshot and bundle have the death event despite pending Memory writer.
            assert [e["event_type"] for e in restore(root).continuity.history] == [
                "SESSION_STARTED",
                "BODY_DIED",
            ]
            assert first.stop_calls == 1 and not events(s, "SELECTED") and body.bread == 1
            release.set()
            restore_release.set()
            if not delay:
                body.hunger = 7
                await s.perception.wait_through(transition(body, "RESTORED"))
            first.reply.set_result("A")
            assert len(model.requests) == 1
            first.proof.set_result(True)
            await until(lambda: len(model.requests) == 2)
            model.requests[-1].reply.set_result("B")
            await until(lambda: s.execution.defers == 1)
            assert body.bread == 1 and not events(s, "SELECTED")
            # Second normal checkpoint through the same saver path; daily disabled
            # so the intentionally older manual bundle remains the sole backup.
            s.persistence.daily = False
            await until(
                lambda: all(
                    s.memory.inspect(f"{s.session_id}:{e['event_id']}")
                    for e in s.individual.continuity.history
                    if e["event_type"] in {"BODY_DIED", "BODY_RESTORED"}
                )
            )
            await s.persistence._cycle(None, periodic=True)
            assert s.individual.generation == 3
        finally:
            release.set()
            restore_release.set()
            if first is not None and not first.proof.done():
                first.proof.set_result(True)
            stop.set()
            await asyncio.wait_for(worker, 3)

    asyncio.run(case())
    final = report(root)
    assert final["missing_retained"] == 0 and final["mismatched_retained"] == 0
    separate = shutil.copytree(root, tmp_path / "restored")
    (bundle,) = list((backups / identity).iterdir())
    assert restore_bundle(separate, bundle) == 2
    restored = report(separate)
    print(
        "final",
        final["generation"],
        "missing",
        final["missing_retained"],
        "backup",
        restored["generation"],
        "missing",
        restored["missing_retained"],
        "retained",
        restored["retained_experiences"],
    )

    async def resume():
        model, body = MockBackend(), SurvivalWorld(health=20, hunger=20)
        stop, worker, s = await started(separate, model, body)
        try:
            assert s.individual.self_id == identity
            assert not events(s, "SELECTED") and body.bread == 1
            body.publish()
            await until(lambda: s.perception.body_available)
            assert not events(s, "SELECTED") and body.bread == 1
        finally:
            stop.set()
            await asyncio.wait_for(worker, 3)

    asyncio.run(resume())
    resumed = report(separate)
    print("restored and started new Session: missing", resumed["missing_retained"])
    assert resumed["missing_retained"] == restored["missing_retained"]
    # A completed manual backup must retain the recorded death's corresponding Memory experience.
    assert restored["missing_retained"] == 0
    prefix = restored["memory_checkpoint_session_prefix"]
    assert prefix == {"status": "COMPLETE", "accepted": 1, "written": 1, "dropped": 0}


@pytest.mark.parametrize("overflow", [False, True])
def test_prefix_timeout_or_overflow_is_not_reported_complete(tmp_path, overflow):
    from relay_v02.memory import memory
    from relay_v02.persistence import Persistence

    root, backups = tmp_path / "self", tmp_path / "backups"
    identity = create(root, "C3 controlled queue", [])
    state = restore(root)
    from uuid import uuid4

    session_id = str(uuid4())

    async def case():
        with memory(root, identity) as db:
            state.continuity.subscribe(db.accept)
            db.queue = asyncio.Queue(maxsize=1)
            state.continuity.session_started(session_id)
            state.continuity.record(
                session_id,
                "BODY_DIED",
                "Perception",
                dict(target="self", body_epoch=1, frame_sequence=2),
            )
            if overflow:
                state.continuity.record(
                    session_id,
                    "BODY_RESTORED",
                    "Perception",
                    dict(target="self", body_epoch=2, frame_sequence=3),
                )
            saver = Persistence(
                state, db, interval=60, directory=backups, memory_fence_timeout=0.05
            )
            if not overflow:
                await saver._cycle((1, "backup"), periodic=False)
                assert saver.last["status"] == "FAILED"
                assert saver.last_memory["status"] == "TIMEOUT"
                assert state.generation == 1 and not backups.exists()
            worker = asyncio.create_task(db.consume())
            try:
                saver.memory_fence_timeout = 2
                await saver._cycle((2, "backup"), periodic=False)
                assert saver.last["status"] == ("INCOMPLETE" if overflow else "SUCCESS")
                assert saver.last_memory["dropped"] == int(overflow)
            finally:
                await db.queue.put(None)
                await worker

    asyncio.run(case())
    sample = report(root)
    assert sample["missing_retained"] == int(overflow)
    assert sample["memory_checkpoint_session_prefix"]["dropped"] == int(overflow)
    (bundle,) = list((backups / identity).iterdir())
    separate = shutil.copytree(root, tmp_path / "restored")
    restore_bundle(separate, bundle)
    assert report(separate)["memory_checkpoint_session_prefix"]["dropped"] == int(overflow)
