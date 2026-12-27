"""Read-only B2 path through the existing JSONL decoder and Runtime."""

import asyncio
import json

import pytest

from adapters.mineflayer.process_session import MineflayerProcessSession
from adapters.mineflayer.python_protocol import (
    MineflayerAdapterProtocolError,
    MineflayerLaunchConfig,
)
from adapters.mineflayer.v02_observe import MineflayerObservationBody
from relay_v02.classification_profiles import minecraft_food_profile
from relay_v02.plugins import MockBackend, Ref
from relay_v02.runtime import start
from relay_v02.storage import create
from test_mineflayer_process_session import (
    FakeProcess,
    ShutdownProcess,
    observation_line,
    shutdown_ack,
    started_line,
    terminal_connection_end,
)


def line(seq, kind, *, inventory=None, health=12.75, food=7, native="session-1"):
    doc = json.loads(observation_line())
    doc.update(seq=seq, kind=kind, session_id=native)
    doc["snapshot"].update(health=health, food=food)
    if inventory is not None:
        doc["snapshot"]["inventory"] = inventory
    return (json.dumps(doc) + "\n").encode()


def connection_end(seq):
    return (
        json.dumps(
            {"type": "connection_end", "seq": seq, "session_id": "session-1", "reason": "fixture"}
        )
        + "\n"
    ).encode()


def setup(monkeypatch, tmp_path, *frames, ack_seq=None):
    bridge = tmp_path / "fixture.mjs"
    bridge.touch()
    rows = [started_line(), *frames]
    proc = FakeProcess(rows) if ack_seq is None else ShutdownProcess(rows, ack_seq)

    async def fake_create(*_, **__):
        return proc

    monkeypatch.setattr(asyncio, "create_subprocess_exec", fake_create)
    return MineflayerObservationBody(MineflayerLaunchConfig(), bridge_path=bridge), proc


def test_runtime_observes_spawn_without_advertising_or_issuing_effects(monkeypatch, tmp_path):
    body, proc = setup(
        monkeypatch,
        tmp_path,
        line(1, "health", health=2, food=1),
        line(2, "spawn"),
        ack_seq=3,
    )
    root = tmp_path / "self"
    create(root, "fixture", [])
    sessions = []

    async def case():
        stop = asyncio.Event()

        def ready(session):
            sessions.append(session)
            stop.set()

        await start(root, MockBackend(), body, stop, ready)

    asyncio.run(case())
    (session,) = sessions
    assert session.supported_operations == frozenset()
    assert session.perception.sequence == 2
    assert session.perception.get("BodyHealth").state.value == 12
    assert session.perception.get("BodyHunger").state.value == 7
    assert session.perception.get("Inventory", "bread").state.value == 3
    assert session.perception.get("Inventory", "apple").state.value == 0
    assert session.perception.get("Threat").state.status == "UNKNOWN"
    assert [json.loads(msg)["type"] for msg in proc.stdin.writes] == ["shutdown"]


def test_observation_removal_and_unknown_have_distinct_values(monkeypatch, tmp_path):
    body, proc = setup(
        monkeypatch,
        tmp_path,
        line(1, "spawn"),
        line(
            2,
            "inventory",
            inventory=[
                {"name": "apple", "count": 30, "slot": 10},
                {"name": "apple", "count": 40, "slot": 11},
            ],
            health=26,
            food=7.5,
        ),
        connection_end(3),
    )

    async def case():
        assert not await body.connect("self", "runtime-session")
        first = await body.observe()
        assert (first.self_id, first.session_id, first.sequence) == ("self", "runtime-session", 1)
        second = await body.observe()
        values = {(s.type, s.subject): s.value for s in second.percepts}
        assert values == {
            ("BodyHealth", "self"): None,
            ("BodyHunger", "self"): None,
            ("BodyOxygen", "self"): 20,
            **{("Inventory", name): None if name == "apple" else 0
               for name in minecraft_food_profile()["edible"]},
        }
        ref = Ref("self", "runtime-session", "run", "request")
        receipt = await body.operate("MOVE", "target", ref)
        assert receipt.reason == "UNSUPPORTED" and receipt.sequence is None
        assert proc.stdin.writes == []
        with pytest.raises(ConnectionError, match="disconnected"):
            await body.observe()
        with pytest.raises(ConnectionError, match="not ready"):
            await body.observe()
        await body.close()
        with pytest.raises(RuntimeError, match="new observation body"):
            await body.connect("self", "new-session")

    asyncio.run(case())
    assert proc.stdin.writes == []
    assert proc.terminated and proc.returncode == -15


@pytest.mark.parametrize("kind", ["death", "respawn", "spawn"])
def test_body_change_fences_old_observations(monkeypatch, tmp_path, kind):
    body, _ = setup(monkeypatch, tmp_path, line(1, "spawn"), line(2, kind), line(3, "health"))

    async def case():
        await body.connect("self", "runtime-session")
        await body.observe()
        with pytest.raises(ConnectionError, match="body changed"):
            await body.observe()
        with pytest.raises(ConnectionError, match="not ready"):
            await body.observe()
        await body.close()

    asyncio.run(case())


def test_child_is_owned_and_terminated_if_startup_reader_cancelled(monkeypatch, tmp_path):
    bridge = tmp_path / "fixture.mjs"
    bridge.touch()
    process = FakeProcess([])

    async def case():
        entered = asyncio.Event()

        async def readline():
            entered.set()
            await asyncio.Event().wait()

        async def fake_create(*args, **kwargs):
            return process

        monkeypatch.setattr(process.stdout, "readline", readline)
        monkeypatch.setattr(asyncio, "create_subprocess_exec", fake_create)
        startup = asyncio.create_task(
            MineflayerProcessSession.launch(MineflayerLaunchConfig(), bridge_path=bridge)
        )
        await asyncio.wait_for(entered.wait(), 1)
        startup.cancel()
        with pytest.raises(asyncio.CancelledError):
            await startup
        assert process.terminated and process.returncode == -15

    asyncio.run(case())


@pytest.mark.parametrize(
    "unexpected",
    [
        line(1, "health"),
        line(2, "health", native="wrong-native"),
    ],
)
def test_native_duplicate_or_other_session_never_reaches_v02(monkeypatch, tmp_path, unexpected):
    body, _ = setup(monkeypatch, tmp_path, line(1, "spawn"), unexpected)

    async def case():
        await body.connect("self", "runtime-session")
        await body.observe()
        with pytest.raises(MineflayerAdapterProtocolError):
            await body.observe()
        with pytest.raises(ConnectionError, match="not ready"):
            await body.observe()
        await body.close()

    asyncio.run(case())


def test_real_jsonl_child_is_started_and_shutdown_without_effects(tmp_path):
    import sys

    bridge = tmp_path / "fixture.py"
    seen = tmp_path / "commands.txt"
    bridge.write_text(
        "import sys\nfrom pathlib import Path\n"
        f"sys.stdout.buffer.write({started_line()!r} + {line(1, 'spawn')!r})\n"
        "sys.stdout.buffer.flush()\n"
        f"Path({str(seen)!r}).write_text(sys.stdin.readline())\n"
        f"sys.stdout.buffer.write({shutdown_ack(2)!r})\n"
        "sys.stdout.buffer.flush()\n"
        "assert sys.stdin.read() == ''\n"
        f"sys.stdout.buffer.write({terminal_connection_end(3)!r})\n"
        "sys.stdout.buffer.flush()\n"
    )

    async def case():
        body = MineflayerObservationBody(
            MineflayerLaunchConfig(), bridge_path=bridge, node_executable=sys.executable
        )
        assert await body.connect("self", "runtime") == frozenset()
        assert (await body.observe()).sequence == 1
        await body.close()

    asyncio.run(case())
    assert json.loads(seen.read_text()) == {"type": "shutdown"}


def test_timeout_escalates_to_kill_only_owned_child(monkeypatch):
    class IgnoresTerminate(FakeProcess):
        def __init__(self):
            super().__init__([])
            self.killed = False

        def terminate(self):
            self.terminated = True

        def kill(self):
            self.killed = True
            self.returncode = -9

        async def wait(self):
            if not self.killed:
                await asyncio.Event().wait()
            return self.returncode

    async def case():
        proc = IgnoresTerminate()
        original = asyncio.wait_for

        async def short(awaitable, timeout):
            return await original(awaitable, timeout=min(timeout, 0.02))

        monkeypatch.setattr(asyncio, "wait_for", short)
        session = MineflayerProcessSession(proc)
        assert await session.terminate() == -9
        assert proc.terminated and proc.killed

    asyncio.run(case())


def test_buffered_frame_after_close_is_not_admitted(monkeypatch, tmp_path):
    body, proc = setup(monkeypatch, tmp_path, line(1, "spawn"))
    before_gate = proc.stdout.readline

    async def case():
        entered, release = asyncio.Event(), asyncio.Event()

        async def readline():
            if proc.stdout.lines:
                return await before_gate()
            entered.set()
            await release.wait()
            return line(2, "health")

        monkeypatch.setattr(proc.stdout, "readline", readline)
        await body.connect("self", "runtime-session")
        assert (await body.observe()).sequence == 1
        pending = asyncio.create_task(body.observe())
        await asyncio.wait_for(entered.wait(), 1)
        with pytest.raises(ConnectionError, match="reader has not joined"):
            await body.close()
        assert proc.stdin.writes == [] and proc.terminated and proc.returncode == -15
        release.set()
        with pytest.raises(ConnectionError, match="closed"):
            await pending

    asyncio.run(case())


def test_duplicate_inventory_slots_are_unknown_not_counted_twice(monkeypatch, tmp_path):
    body, _ = setup(
        monkeypatch,
        tmp_path,
        line(
            1,
            "spawn",
            inventory=[
                {"name": "bread", "count": 2, "slot": 10},
                {"name": "apple", "count": 3, "slot": 10},
            ],
        ),
        ack_seq=2,
    )

    async def case():
        await body.connect("self", "runtime-session")
        first = await body.observe()
        assert [state.value for state in first.percepts] == [12, 7, 20] + [None] * len(minecraft_food_profile()["edible"])
        await body.close()

    asyncio.run(case())
