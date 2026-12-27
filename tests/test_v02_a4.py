"""A4 save ordering, isolated restore and real CLI/Console protocol."""

import asyncio
import json
import os
import socket
import subprocess
import sys
import time
from datetime import datetime
from urllib.error import HTTPError
from urllib.request import Request, urlopen

import pytest

from relay_v02 import backup, storage
from relay_v02.memory import memory
from relay_v02.persistence import Persistence
from test_v02_a2 import until


@pytest.fixture
def self_root(tmp_path):
    root = tmp_path / "self"
    storage.create(root, "落ち着いて考える", ["以前の経験"])
    return root


@pytest.mark.parametrize("boundary", ["memory", "replace", "directory_sync"])
def test_checkpoint_publication_order_and_failure(self_root, monkeypatch, boundary):
    before = storage.restore(self_root)
    alternate = self_root / "save_b.json"
    events = []
    original_fsync = os.fsync
    original_replace = os.replace

    class DB:
        def commit(self):
            events.append("memory")
            if boundary == "memory":
                raise OSError("commit failed")

    def sync(fd):
        events.append("json_sync")
        return original_fsync(fd)

    def replace(src, dst):
        events.append("replace")
        if boundary == "replace":
            raise OSError("publication failed")
        return original_replace(src, dst)

    def dirsync(path):
        events.append("directory_sync")
        raise OSError("directory sync failed")

    with monkeypatch.context() as patch:
        patch.setattr(os, "fsync", sync)
        patch.setattr(os, "replace", replace)
        patch.setattr(storage, "sync_dir", dirsync)
        with pytest.raises(OSError):
            before.save(DB(), before.snapshot())
    assert (
        events
        == ["json_sync", "memory", "replace", "directory_sync"][
            : {"memory": 2, "replace": 3, "directory_sync": 4}[boundary]
        ]
    )
    assert (self_root / "save_a.json").is_file()
    assert alternate.exists() == (boundary == "directory_sync")
    assert storage.restore(self_root).generation == (2 if alternate.exists() else 1)


def test_corrupt_latest_falls_back_but_never_invents_state(self_root):
    state = storage.restore(self_root)
    with memory(self_root, state.self_id) as db:
        state.save(db, state.snapshot())
    (self_root / "save_b.json").write_text("{")
    assert storage.restore(self_root).generation == 1
    (self_root / "save_a.json").write_text("{")
    with pytest.raises(ValueError, match="no valid Save Point"):
        storage.restore(self_root)


def write_bundle(self_root, parent):
    state = storage.restore(self_root)
    path = backup.publish(state, parent, kind="manual", day="20261213")
    return parent / state.self_id / path


def test_failed_backup_does_not_publish_or_rotate_last_good(self_root, tmp_path, monkeypatch):
    parent = tmp_path / "daily"
    previous = write_bundle(self_root, parent)
    state = storage.restore(self_root)

    def fail(src, dest):
        dest.write_bytes(b"stub")
        raise TimeoutError("backup interrupted")

    monkeypatch.setattr(backup, "online_backup", fail)
    with pytest.raises(TimeoutError):
        backup.publish(state, parent, 1, kind="manual")
    assert backup.generations(previous.parent) == [previous]
    assert list(previous.parent.iterdir()) == [previous]


def test_daily_catchup_duplicate_and_shared_retention(self_root, tmp_path):
    state = storage.restore(self_root)
    base = tmp_path / "daily"
    assert backup.publish(state, base, 2, day="20261212")
    assert backup.publish(state, base, 2, day="20261212") is None
    assert backup.publish(state, base, 2, day="20261213")
    manual = backup.publish(state, base, 2, kind="manual", day="20261213")
    assert len(backup.generations(base / state.self_id)) == 2
    assert manual in [p.name for p in backup.generations(base / state.self_id)]
    assert not any("20261212" in p.name for p in backup.generations(base / state.self_id))


@pytest.mark.parametrize("phase", ["self.json", "soul.txt", "save_a.json", "memory.sqlite3"])
@pytest.mark.parametrize("rollback", [False, True])
def test_interrupted_restore_blocks_start_and_preserves_lock_and_provenance(
    self_root, tmp_path, monkeypatch, phase, rollback
):
    state = storage.restore(self_root)
    old_inode = (self_root / "self.lock").stat().st_ino
    state.generation = 799
    with memory(self_root, state.self_id) as db:
        db._store(dict(session_id="A", event_id="107", payload={"target": "bread"}))
        state.save(db, state.snapshot())
        bundle = write_bundle(self_root, tmp_path / "backup")
        state.generation = 998
        state.save(db, state.snapshot())
        state.save(db, state.snapshot())
    original = os.replace

    def interrupt(src, dst):
        if dst == self_root / phase:
            raise OSError("simulated interruption")
        return original(src, dst)

    with monkeypatch.context() as patch:
        patch.setattr(os, "replace", interrupt)
        with pytest.raises(OSError):
            backup.restore_bundle(self_root, bundle)
    assert (self_root / backup.RESTORE_MARKER).exists()
    with pytest.raises(ValueError, match="restore incomplete"), storage.exclusive(self_root):
        pytest.fail("incomplete restore allowed ordinary startup")
    with pytest.raises(ValueError, match="restore incomplete"):
        storage.create(self_root, "new", [])
    assert backup.restore_bundle(self_root, rollback=rollback) == (1000 if rollback else 800)
    assert (self_root / "self.lock").stat().st_ino == old_inode
    assert not (self_root / backup.RESTORE_MARKER).exists()
    if not rollback:
        assert not (self_root / "save_b.json").exists()
    with memory(self_root, state.self_id) as db:
        assert db.inspect("A:107")["payload"]["session_id"] == "A"
        assert db.inspect("B:107") is None


def test_manual_work_does_not_overlap_and_periodic_fails_closed(tmp_path):
    class State:
        root = tmp_path
        generation = 1

        def snapshot(self):
            return {"saved_at": 1000}

        def save(self, db, data):
            raise OSError("disk full")

    async def scenario():
        class DB:
            def checkpoint_prefix(self):
                return 0, 0

            async def wait_checkpoint_prefix(self, prefix):
                return {"accepted": 0, "written": 0, "dropped": 0, "status": "COMPLETE"}

        save = Persistence(
            State(),
            DB(),
            interval=0.01,
            daily_minute=60,
            clock=lambda: datetime(2026, 12, 14, 0, 59),
        )
        assert save._day() == "20261213"
        stop = asyncio.Event()
        first = save.accept("backup", False)
        assert first["status"] == "ACCEPTED"
        assert save.accept("save", False)["status"] == "BUSY"
        worker = asyncio.create_task(save.serve(stop))
        await until(lambda: save.last is not None)
        assert save.last["status"] == "FAILED" and save.failures == 0
        with pytest.raises(OSError, match="disk full"):
            await asyncio.wait_for(worker, 2)
        assert save.failures == 3

    asyncio.run(scenario())


def test_console_real_process_and_uds_are_independent(tmp_path):
    # Reserve a loopback port just to choose an ephemeral test port; the Console
    # binds it from its own process. Run this on Linux with AF_UNIX available.
    with socket.socket() as candidate:
        candidate.bind(("127.0.0.1", 0))
        port = candidate.getsockname()[1]
    cfg = tmp_path / "relay.toml"
    cfg.write_text('directory="self"\nsoul="落ち着く"\nworld="mock_survival"\nbackup_daily=false\n')
    cmd = [sys.executable, "-m", "relay_v02.cli", "--config", str(cfg)]
    subprocess.run([*cmd, "create"], check=True, capture_output=True, timeout=5)
    host = f"http://127.0.0.1:{port}"

    def call(path, manage=False, origin=None):
        params = (
            {
                "data": b"{}",
                "headers": {
                    "Origin": origin or host,
                    "X-Relay-Console": "manage",
                    "Content-Type": "application/json",
                },
            }
            if manage
            else {}
        )
        with urlopen(Request(host + path, **params), timeout=4) as response:
            raw = response.read()
            return json.loads(raw) if path.startswith("/api/") else raw.decode()

    def await_value(func, predicate):
        last = None
        for _ in range(160):
            try:
                last = func()
                if predicate(last):
                    return last
            except OSError:
                pass
            time.sleep(0.035)
        pytest.fail(f"never reached target state: {last!r}")

    root = tmp_path / "self"
    stop_cmd = "/api/self/shutdown"
    proc = None
    try:
        proc = subprocess.Popen(
            [*cmd, "console", "--port", str(port)],
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )
        await_value(lambda: call("/api/self/status"), lambda r: r["status"] == "STOPPED")
        assert "Relay Console" in call("/")
        assert "AbortController" in call("/assets/console.js")
        with pytest.raises(HTTPError) as error:
            call("/api/self/start", True, "http://other.invalid")
        assert error.value.code == 403
        assert call("/api/self/start", True)["status"] == "ACCEPTED"
        state = await_value(lambda: call("/api/self/status"), lambda r: r["status"] == "RUNNING")
        old = state["session_id"]
        assert (root / "runtime.sock").stat().st_mode & 0o777 == 0o600
        history = await_value(
            lambda: call("/api/self/inspect/timeline"),
            lambda r: len(r.get("data", {}).get("events", [])) == 7,
        )
        displayed = call("/api/self/inspect/cognition?prompt=true")["data"]["latest"]
        assert json.loads(displayed["prompt"])["options"] == displayed["presented"]
        assert displayed["presented"][displayed["selected"]]["skill"]["skill_id"] == "REST"
        for _ in range(3):
            assert call("/api/self/inspect/timeline") == history
        # Losing the Console listener is not a Self shutdown.
        proc.terminate()
        proc.wait(timeout=5)
        with pytest.raises(ValueError, match="locked"), storage.exclusive(root):
            pytest.fail("Console shutdown released Self lock")
        proc = subprocess.Popen(
            [*cmd, "console", "--port", str(port)],
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )
        assert (
            await_value(lambda: call("/api/self/status"), lambda r: r["status"] == "RUNNING")[
                "session_id"
            ]
            == old
        )
        accepted = call("/api/self/backup", True)
        assert accepted["status"] == "ACCEPTED"
        await_value(
            lambda: call("/api/self/status"),
            lambda r: (
                r.get("save", {}).get("last", {}).get("status") == "SUCCESS"
                if r.get("save", {}).get("last")
                else False
            ),
        )
        assert call("/api/self/restart", True)["status"] == "ACCEPTED"
        new = await_value(
            lambda: call("/api/self/status"),
            lambda r: r["status"] == "RUNNING" and r.get("session_id") != old,
        )
        assert new["session_id"] != old
        assert call(stop_cmd, True)["status"] == "ACCEPTED"
        await_value(lambda: call("/api/self/status"), lambda r: r["status"] == "STOPPED")
    finally:
        if proc and proc.poll() is None:
            try:
                call(stop_cmd, True)
            except OSError:
                pass
            proc.terminate()
            proc.wait(timeout=5)
