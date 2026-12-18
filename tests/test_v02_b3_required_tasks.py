"""RT09/10: a required loop can't disappear silently. No sockets or live Backend."""

import asyncio
import sqlite3

import pytest

from relay_v02 import runtime
from relay_v02.memory import Memory
from relay_v02.plugins import MockBackend, MockWorldBody
from relay_v02.storage import create, exclusive, restore

SERVICES = [
    (runtime, "receive", "reader"),
    (Memory, "consume", "memory"),
    (runtime.Execution, "serve", "execution"),
    (runtime.Persistence, "serve", "saver"),
]


@pytest.fixture
def root(tmp_path):
    path = tmp_path / "self"
    create(path, "fixture", [])
    return path


def released(root, session, backend, body, tasks, *, normal=False):
    assert backend.restart_safe and body.restart_safe
    assert asyncio.all_tasks() == tasks
    with pytest.raises(sqlite3.ProgrammingError):
        session.memory.classify("bread")
    with exclusive(root):
        state = restore(root)
        assert state.generation == (2 if normal else 1)
        assert bool(state.continuity.history) == normal


@pytest.mark.parametrize("service,method,label", SERVICES)
@pytest.mark.parametrize("fault", ["exception", "return", "cancel", "prestart", "late_stop"])
def test_required_task_loss_skips_final_save(root, monkeypatch, service, method, label, fault):
    class FixtureFault(Exception):
        pass

    async def case():
        stop = asyncio.Event()
        backend, body = MockBackend(), MockWorldBody()
        sessions = []
        before = asyncio.all_tasks()

        async def lose(*args):
            if fault == "exception":
                raise FixtureFault
            if fault == "cancel":
                asyncio.current_task().cancel()
                await asyncio.sleep(0)
            if fault == "late_stop":
                # The request must not legitimize a return that has already happened.
                asyncio.get_running_loop().call_soon(stop.set)

        if fault == "prestart":
            create_task = asyncio.TaskGroup.create_task

            def cancel_before_start(group, coro, **kwargs):
                task = create_task(group, coro, **kwargs)
                if task.get_name() == label:
                    task.cancel()
                return task

            monkeypatch.setattr(asyncio.TaskGroup, "create_task", cancel_before_start)
        else:
            monkeypatch.setattr(service, method, lose)
        expected = FixtureFault if fault == "exception" else pytest.RaisesExc(
            RuntimeError, match=f"required task lost: {label}"
        )
        with pytest.RaisesGroup(expected, flatten_subgroups=True):
            async with asyncio.timeout(1):
                await runtime.start(root, backend, body, stop, sessions.append)
        assert stop.is_set() == (fault == "late_stop")
        released(root, sessions[0], backend, body, before)

    asyncio.run(case())


@pytest.mark.parametrize("mode", ["immediate", "active", "parent_cancel"])
def test_stop_is_not_task_loss(root, mode):
    async def case():
        stop = asyncio.Event()
        backend, body = MockBackend(), MockWorldBody()
        before = asyncio.all_tasks()
        ready = asyncio.get_running_loop().create_future()

        def active(session):
            ready.set_result(session)
            if mode == "immediate":
                stop.set()

        async with asyncio.timeout(2):
            job = asyncio.create_task(runtime.start(root, backend, body, stop, active))
            session = await ready
            if mode == "parent_cancel":
                job.cancel()
                with pytest.raises(asyncio.CancelledError):
                    await job
            else:
                stop.set()
                await job
        released(root, session, backend, body, before, normal=mode != "parent_cancel")

    asyncio.run(case())


@pytest.mark.parametrize("fault", ["full_return", "full_cancel", "sentinel_cancel", "late_reader"])
def test_consumer_and_reader_are_still_required_during_shutdown(root, monkeypatch, fault):
    async def case():
        stop, posting, drained = asyncio.Event(), asyncio.Event(), asyncio.Event()
        backend, body = MockBackend(), MockWorldBody()
        before, sessions = asyncio.all_tasks(), []

        class Queue(asyncio.Queue):
            async def put(self, value):
                assert value is None
                posting.set()
                await super().put(value)

        def active(session):
            sessions.append(session)
            session.memory.queue = Queue(maxsize=1)
            if fault.startswith("full"):
                session.memory.queue.put_nowait(object())
            stop.set()

        async def consumer(db):
            await posting.wait()
            if fault == "full_return":
                return
            if not fault.startswith("full"):
                assert await db.queue.get() is None
                drained.set()
            if fault.endswith("cancel"):
                raise asyncio.CancelledError

        async def reader(*_):
            try:
                await asyncio.Event().wait()
            except asyncio.CancelledError:
                # Suppressing the requested cancellation and returning is not a normal exit.
                await drained.wait()
                await asyncio.sleep(0)

        label = "reader" if fault == "late_reader" else "memory"
        if label == "reader":
            monkeypatch.setattr(runtime, "receive", reader)
        monkeypatch.setattr(Memory, "consume", consumer)
        with pytest.RaisesGroup(pytest.RaisesExc(RuntimeError, match=f"required task lost: {label}")):
            async with asyncio.timeout(2):
                await runtime.start(root, backend, body, stop, active)
        assert posting.is_set()
        released(root, sessions[0], backend, body, before)

    asyncio.run(case())


def test_parent_cancellation_during_drain_reaches_worker_only_once(root, monkeypatch):
    async def case():
        stop, draining = asyncio.Event(), asyncio.Event()
        backend, body = MockBackend(), MockWorldBody()
        before, sessions, counts = asyncio.all_tasks(), [], []

        async def worker(self, signal):
            await signal.wait()
            draining.set()
            try:
                await asyncio.Event().wait()
            finally:
                counts.append(asyncio.current_task().cancelling())

        def active(session):
            sessions.append(session)
            stop.set()

        monkeypatch.setattr(runtime.Execution, "serve", worker)
        async with asyncio.timeout(2):
            job = asyncio.create_task(runtime.start(root, backend, body, stop, active))
            await draining.wait()
            job.cancel()
            with pytest.raises(asyncio.CancelledError):
                await job
        assert counts == [1]
        released(root, sessions[0], backend, body, before)

    asyncio.run(case())
