"""Real Runtime/SQLite/flock through Launcher, only peer fault and IPC mocked."""
import asyncio
from contextlib import asynccontextmanager, contextmanager
from copy import deepcopy

import pytest

from relay_v02 import cli, runtime
from relay_v02.memory import memory
from relay_v02.plugins import BodyTransportLost, MockWorldBody
from relay_v02.state import Understanding
from relay_v02.storage import create, exclusive, restore


@pytest.mark.parametrize("variant", ["normal", "oldest", "unlock_relock"])
def test_managed_restart_keeps_lock_and_uses_last_checkpoint(tmp_path, monkeypatch, variant):
    root = tmp_path / "self"
    create(root, "fixture", ["oldest"])
    oldest = restore(root)
    old = restore(root)
    old.understanding = Understanding.initial(["newest"])
    with exclusive(root), memory(root, old.self_id) as db:
        old.save(db, old.snapshot())
    assert old.generation == oldest.generation + 1
    assert old.understanding != oldest.understanding
    backoff, lock = [], None
    sessions, bodies = [], []

    def locked():
        try:
            with exclusive(root):
                pass
        except ValueError as exc:
            assert "already locked" in str(exc)
        else:
            raise AssertionError("second writer")

    class Body(MockWorldBody):
        async def observe(self):
            if len(bodies) == 1 and self.frames.empty():
                locked()
                raise BodyTransportLost("controlled reader loss")
            return await super().observe()

    def body(_):
        locked()
        assert len(backoff) == len(bodies)
        assert all(item.restart_safe for item in bodies)
        bodies.append(Body())
        return bodies[-1]

    @asynccontextmanager
    async def endpoint(*_):
        yield

    def active(session):
        locked()
        sessions.append(session.session_id)
        assert session.individual.self_id == old.self_id
        assert session.individual.understanding == old.understanding, "expected newest"
        assert session.individual.generation == old.generation
        if len(sessions) == 1:
            session.individual.understanding = Understanding.initial(["unsaved"])
        else:
            session.execution.cognition.stop.set()

    monkeypatch.setattr(cli, "endpoint", endpoint)
    monkeypatch.setattr(cli, "runtime_window", endpoint)
    monkeypatch.setattr(cli, "_new_world", body)
    monkeypatch.setattr(cli, "active", active)
    original_wait = asyncio.wait_for

    @contextmanager
    def launcher_lock(path):
        nonlocal lock
        lock = exclusive(path)
        lock.__enter__()
        try:
            yield
        finally:
            lock.__exit__(None, None, None)

    async def wait(awaitable, timeout):
        nonlocal lock
        if timeout != 7:
            return await original_wait(awaitable, timeout)
        awaitable.close()
        assert len(bodies) == len(sessions) == 1 and bodies[0].restart_safe
        assert restore(root).understanding == old.understanding
        backoff.append(True)
        if variant == "unlock_relock":
            lock.__exit__(None, None, None)
            try:
                locked()
            finally:
                lock = exclusive(root)
                lock.__enter__()
        else:
            locked()
        raise TimeoutError

    def pick_checkpoint(path):
        return deepcopy(oldest) if variant == "oldest" and backoff else restore(path)

    monkeypatch.setattr(cli, "exclusive", launcher_lock)
    monkeypatch.setattr(asyncio, "wait_for", wait)
    monkeypatch.setattr(runtime, "restore", pick_checkpoint)
    def launch():
        asyncio.run(cli.launch(root, 60, "mock", restart_policy=cli.RestartPolicy(delay_seconds=7)))

    if variant == "unlock_relock":
        with pytest.raises(AssertionError, match="second writer"):
            launch()
        assert len(sessions) == len(backoff) == 1
        return
    if variant == "oldest":
        with pytest.RaisesGroup(pytest.RaisesExc(AssertionError, match="newest"),
                               flatten_subgroups=True):
            launch()
        assert len(sessions) == 2 and len(backoff) == 1
        return
    launch()
    assert len(sessions) == len(set(sessions)) == 2
    assert all(item.restart_safe for item in bodies)
    with exclusive(root):
        final = restore(root)
        assert final.generation == old.generation + 1
        assert final.understanding == old.understanding
        assert [event["session_id"] for event in final.continuity.history] == sessions[1:]
