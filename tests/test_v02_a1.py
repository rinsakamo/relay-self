import asyncio
import json
import os
import select
import shutil
import signal
import sqlite3
import subprocess
import sys
from contextlib import closing
from pathlib import Path
from uuid import UUID

import pytest

from relay_v02.cli import config
from relay_v02.memory import Memory
from relay_v02.perception import Frame, Perception, State
from relay_v02.plugins import MockBackend, MockWorldBody
from relay_v02.runtime import start
from relay_v02.storage import create, exclusive, restore


@pytest.fixture
def root(tmp_path):
    path = tmp_path / "self #1"
    create(path, "探究心", [])
    return path


def cycle(root, **kw):
    async def run():
        stop = asyncio.Event()
        sessions = []
        world, backend = MockWorldBody(), MockBackend()

        def active(s):
            assert backend.connected and world.connected
            assert s.memory.classify("apple") == "Food" and s.memory.classify("x") == "Unknown"
            assert s.perception.get("BodyHunger").state.value == 12
            assert not s.supported_operations
            sessions.append(s)
            stop.set()

        before = asyncio.all_tasks()
        await start(root, backend, world, stop, active, **kw)
        assert not backend.connected and not world.connected
        assert asyncio.all_tasks() == before
        with pytest.raises(sqlite3.ProgrammingError):
            sessions[0].memory.classify("apple")
        return sessions[0]

    return asyncio.run(run())


def test_empty_and_soul(root):
    s = cycle(root)
    assert s.individual.understanding.entries == []
    soul = s.individual.soul
    assert soul.get_prompt(2) is None and soul.get_prompt(3) == ("探究心", soul.version)
    (root / "soul.txt").write_text("慎重")
    new = cycle(root)
    assert new.individual.soul.version != soul.version
    assert new.individual.soul.text == "慎重"
    assert [e["session_id"] for e in restore(root).continuity.history] == [
        s.session_id,
        new.session_id,
    ]


def test_cli_real_process_restart_and_exclusion(tmp_path):
    cfg = tmp_path / "relay.toml"
    cfg.write_text('directory="data"\nsoul="好奇心"\ninitial_self=["私の名前はRelayである。"]')
    root = tmp_path / "data"
    env = dict(os.environ, PYTHONPATH=str(Path(__file__).resolve().parents[1] / "src"))
    cmd = [sys.executable, "-m", "relay_v02.cli", "--config", str(cfg)]

    def run(action):
        return subprocess.run([*cmd, action], env=env, text=True, capture_output=True, timeout=8)

    assert run("start").returncode == 1 and not root.exists()
    created = json.loads(run("create").stdout)
    assert created["status"] == "CREATED" and UUID(created["self_id"]).version == 4
    original = restore(root)
    assert original.generation == 1 and original.continuity.history == []
    assert run("create").returncode == 1
    (note,) = original.understanding.entries
    assert note["text"] == "私の名前はRelayである。" and note["lenses"] == ["SELF"]
    assert note["goal_tags"] == ["GENERAL"] and note["epistemic_status"] == "REMEMBERED"
    cfg.write_text('directory="data"\nsoul="変更"\ninitial_self=["別名"]')

    def records():
        with closing(sqlite3.connect(root / "memory.sqlite3")) as db:
            return db.execute("select * from records order by id").fetchall()

    seed = records()
    assert len(seed) == 4 and all(row[1] == "CLASSIFICATION" and row[3] == "INNATE" for row in seed)
    sessions = []
    for sig in (signal.SIGTERM, signal.SIGINT):
        with subprocess.Popen([*cmd, "start"], env=env, stdout=subprocess.PIPE, text=True) as proc:
            try:
                assert select.select([proc.stdout], [], [], 8)[0]
                msg = json.loads(proc.stdout.readline())
                assert msg["status"] == "ACTIVE" and msg["self_id"] == created["self_id"]
                assert msg["BodyHealth"] == 20 and UUID(msg["session_id"]).version == 4
                sessions.append(msg["session_id"])
                for action in ("create", "start"):
                    assert "locked" in run(action).stderr
                proc.send_signal(sig)
                assert proc.wait(timeout=8) == 0
            finally:
                if proc.poll() is None:
                    proc.kill()
    state = restore(root)
    assert len(set(sessions)) == 2
    assert [e["session_id"] for e in state.continuity.history] == sessions
    assert state.soul.text == "好奇心" and state.understanding == original.understanding
    assert records() == seed


@pytest.mark.parametrize(
    "setting",
    [
        "x=1",
        'world="paper"',
        'backend="gpu"',
        "save_seconds=true",
        "initial_self=[1]",
        'directory=""',
        'soul=""',
        "[",
    ],
)
def test_invalid_config(tmp_path, setting):
    path = tmp_path / "test.toml"
    path.write_text('directory="dir"\nsoul="s"\n' + setting)
    with pytest.raises(ValueError):
        config(path, True)
    assert not (tmp_path / "dir").exists()


@pytest.mark.parametrize("filename", ["self.json", "save_a.json", "memory.sqlite3", "soul.txt"])
@pytest.mark.parametrize("missing", [True, False])
def test_no_auto_repair(root, filename, missing):
    path = root / filename
    if missing:
        path.unlink()
    else:
        path.write_bytes(b"\xff")
    with pytest.raises((ValueError, OSError, sqlite3.Error)):
        cycle(root)
    assert not path.exists() if missing else path.read_bytes() == b"\xff"
    assert not (root / "save_b.json").exists()
    with exclusive(root):
        pass


@pytest.mark.parametrize("filename", ["self.json", "save_a.json", "memory.sqlite3"])
def test_foreign_even_with_valid_other_slot(root, filename):
    cycle(root)
    other = root.parent / "other"
    create(other, "別", [])
    shutil.copyfile(other / filename, root / filename)
    with pytest.raises(ValueError, match="foreign|mismatch"):
        cycle(root)


@pytest.mark.parametrize("damage", ["parse", "generation", "history", "understanding", "version"])
def test_fallback_and_republish(root, damage):
    cycle(root)
    latest = root / "save_b.json"
    data = json.loads(latest.read_text())
    if damage == "generation":
        data["generation"] = True
    if damage == "history":
        data["continuity"]["history"][0].pop("event_id")
    if damage == "understanding":
        data["understanding"]["entries"] = [None]
    if damage == "version":
        data["format_version"] = 999
    latest.write_text("{" if damage == "parse" else json.dumps(data))
    assert restore(root).generation == 1
    session = cycle(root)
    assert restore(root).continuity.history[0]["session_id"] == session.session_id
    assert restore(root).generation == 2
    assert json.loads((root / "save_a.json").read_text())["generation"] == 1


def test_unfinished_restore(root):
    (root / "restore.incomplete").mkdir()
    with pytest.raises(ValueError, match="incomplete"):
        cycle(root)
    with pytest.raises(ValueError, match="incomplete"):
        create(root, "s", [])


def test_failed_memory_commit_keeps_both_slots(root, monkeypatch):
    cycle(root)
    before = {p: p.read_bytes() for p in root.iterdir()}

    def fail(_):
        raise sqlite3.OperationalError("commit")

    monkeypatch.setattr(Memory, "commit", fail)
    with pytest.raises(sqlite3.OperationalError):
        cycle(root)
    assert {p: p.read_bytes() for p in root.iterdir()} == before


def test_perception_atomic_diff_and_freshness():
    p = Perception("a", "session")
    events = []
    token = p.subscribe({"BodyHealth"}, events.append)

    def frame(seq, *items, session="session"):
        return Frame("a", session, seq, seq * 50, items)

    health = State("BodyHealth", 20)
    unknown = State("BodyHealth", None)
    assert p.get("BodyHealth").state.status == "UNKNOWN"
    assert not p.receive(frame(100, health, session="old"))
    assert p.receive(frame(1, health))
    assert not p.receive(frame(1, unknown))
    assert p.receive(frame(2, health))
    assert p.get("BodyHealth").frame.sequence == 2
    p.receive(frame(3, State("BodyHunger", 8)))
    assert p.get("BodyHealth").frame.sequence == 2
    with pytest.raises(ValueError):
        p.receive(frame(4, unknown, State("BodyHunger", True)))
    assert p.sequence == 3 and p.get("BodyHealth").state == health
    p.receive(frame(4, unknown))
    p.receive(frame(5, unknown))
    p.receive(frame(6, health))
    p.receive(frame(7, State("BodyHealth", 19)))
    p.unsubscribe(token)
    p.receive(frame(8, unknown))
    assert [e.state.value for e in events] == [20, None, 20, 19]


def test_ready_timeout_releases_resources(root):
    class Silent(MockWorldBody):
        async def observe(self):
            await asyncio.Event().wait()

    backend, world = MockBackend(), Silent()
    with pytest.raises(TimeoutError):
        asyncio.run(start(root, backend, world, asyncio.Event(), pytest.fail, timeout=0.03))
    assert not backend.connected and not world.connected
    assert restore(root).generation == 1
    cycle(root)


def test_live_reader_and_autosave(root):
    async def run():
        stop = asyncio.Event()
        world = MockWorldBody()
        active = asyncio.Future()
        task = asyncio.create_task(
            start(root, MockBackend(), world, stop, active.set_result, interval=0.02)
        )
        try:
            s = await asyncio.wait_for(active, 2)
            world.frames.put_nowait(
                Frame(s.individual.self_id, s.session_id, 2, 200, (State("BodyHealth", 18),))
            )
            async with asyncio.timeout(2):
                while s.individual.generation < 2:
                    await asyncio.sleep(0.01)
            assert s.perception.get("BodyHealth").state.value == 18
            assert restore(root).continuity.sequence == 1
        finally:
            stop.set()
            await task

    asyncio.run(run())
    assert restore(root).generation >= 3 and restore(root).continuity.sequence == 1


def test_stop_while_connecting(root):
    async def run():
        entered = asyncio.Event()
        stop = asyncio.Event()

        class Waiting(MockWorldBody):
            async def connect(self, *args):
                self.connected = True
                entered.set()
                await asyncio.Event().wait()

        backend, world = MockBackend(), Waiting()
        task = asyncio.create_task(start(root, backend, world, stop, pytest.fail))
        await asyncio.wait_for(entered.wait(), 2)
        stop.set()
        await asyncio.wait_for(task, 2)
        assert not backend.connected and not world.connected

    asyncio.run(run())
    assert restore(root).generation == 1
    cycle(root)


def test_stop_during_commit(root, monkeypatch):
    import threading

    entered, release = threading.Event(), threading.Event()
    original = Memory.commit

    def held(db):
        entered.set()
        assert release.wait(4)
        original(db)

    monkeypatch.setattr(Memory, "commit", held)

    async def run():
        stop = asyncio.Event()
        task = asyncio.create_task(
            start(root, MockBackend(), MockWorldBody(), stop, lambda s: None, interval=0.02)
        )
        try:
            assert await asyncio.to_thread(entered.wait, 2)
            stop.set()
            await asyncio.sleep(0.02)
            assert not task.done()
            with pytest.raises(ValueError, match="locked"), exclusive(root):
                pytest.fail()
        finally:
            release.set()
            await task

    asyncio.run(run())
    assert restore(root).generation == 3


def test_removed_seeds_stay_removed(root):
    with closing(sqlite3.connect(root / "memory.sqlite3")) as db:
        db.execute("delete from records where target_type='bread'")
        db.commit()
    cycle(root)
    with closing(sqlite3.connect(root / "memory.sqlite3")) as db:
        assert db.execute("select count(*) from records").fetchone() == (3,)


def test_both_generations_bad(root):
    cycle(root)
    for slot in ("a", "b"):
        (root / f"save_{slot}.json").write_text("{}")
    with pytest.raises(ValueError, match="no valid"):
        cycle(root)
