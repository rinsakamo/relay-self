import asyncio
import json
from pathlib import Path

import pytest

from adapters.mineflayer.process_session import (
    MineflayerProcessEnded,
    MineflayerProcessSession,
    MineflayerProcessStartError,
)
from adapters.mineflayer.python_protocol import (
    MINEFLAYER_VERSION,
    MineflayerLaunchConfig,
    MineflayerObservation,
)


def started_line() -> bytes:
    return (
        json.dumps(
            {
                "type": "adapter_started",
                "session_id": "session-1",
                "seq": 0,
                "mineflayer_version": MINEFLAYER_VERSION,
                "config": {
                    "host": "127.0.0.1",
                    "port": 25565,
                    "username": "RelaySelf",
                    "version": None,
                },
            }
        )
        + "\n"
    ).encode()


def observation_line() -> bytes:
    return (
        json.dumps(
            {
                "type": "observation",
                "session_id": "session-1",
                "seq": 1,
                "kind": "health",
                "snapshot": {
                    "health": 12,
                    "food": 7,
                    "food_saturation": 5,
                    "oxygen_level": 20,
                    "position": {"x": 1, "y": 64, "z": 2},
                    "time": {
                        "time_of_day": 13000,
                        "day": 2,
                        "is_day": False,
                    },
                    "inventory": [
                        {"name": "bread", "count": 3, "slot": 10},
                    ],
                    "nearby_entities": [],
                    "nearby_entities_coverage": {
                        "source_scope": "mineflayer_entity_registry",
                        "max_distance": 16,
                        "max_entities": 16,
                        "candidate_count": 0,
                        "truncated": False,
                    },
                },
            }
        )
        + "\n"
    ).encode()


class FakeStdin:
    def __init__(self) -> None:
        self.writes: list[bytes] = []
        self.drain_count = 0
        self.closed = False

    def write(self, value: bytes) -> None:
        self.writes.append(value)

    def close(self) -> None:
        self.closed = True

    async def drain(self) -> None:
        self.drain_count += 1


class FakeStdout:
    def __init__(self, lines: list[bytes]) -> None:
        self.lines = list(lines)

    async def readline(self) -> bytes:
        if not self.lines:
            return b""
        return self.lines.pop(0)


class FakeProcess:
    def __init__(self, lines: list[bytes]) -> None:
        self.stdin = FakeStdin()
        self.stdout = FakeStdout(lines)
        self.returncode: int | None = None
        self.terminated = False
        self.wait_count = 0

    async def wait(self) -> int:
        self.wait_count += 1
        if self.returncode is None:
            self.returncode = 0
        return self.returncode

    def terminate(self) -> None:
        self.terminated = True
        self.returncode = -15


def shutdown_ack(seq):
    return (json.dumps({"type": "shutdown_ack", "seq": seq, "session_id": "session-1"}) + "\n").encode()


def terminal_connection_end(seq):
    return (json.dumps({"type": "connection_end", "seq": seq, "session_id": "session-1",
                        "reason": "fixture"}) + "\n").encode()


class ShutdownProcess(FakeProcess):
    """The child ACKs only after the request, and reaches EOF only after stdin closes."""

    def __init__(self, lines, ack_seq, *, queued_line=None):
        super().__init__(lines)
        initial_read = self.stdout.readline
        requested = asyncio.Event()
        write = self.stdin.write
        ended = False

        def stdin_write(data):
            write(data)
            assert [json.loads(row) for row in self.stdin.writes] == [{"type": "shutdown"}]
            requested.set()

        async def read():
            nonlocal ended
            if self.stdout.lines:
                return await initial_read()
            if ended:
                return b""
            await requested.wait()
            if queued_line is not None:
                self.stdout.lines.append(queued_line)
            self.stdout.lines.append(shutdown_ack(ack_seq))
            # The terminal row will not be exposed before stdin is closed.
            return await initial_read()

        self.stdin.write = stdin_write

        async def read_terminal():
            nonlocal ended
            if self.stdout.lines:
                return await initial_read()
            if self.stdin.closed:
                if ended:
                    return b""
                ended = True
                return terminal_connection_end(ack_seq + 1)
            return await read()

        self.stdout.readline = read_terminal


def test_launch_uses_target_local_bridge_and_consumes_started_message(
    monkeypatch,
    tmp_path: Path,
) -> None:
    bridge = tmp_path / "bridge.mjs"
    bridge.write_text("// fixture", encoding="utf-8")
    process = FakeProcess([started_line()])
    calls: list[tuple[object, ...]] = []

    async def fake_create(*args, **kwargs):
        calls.append((*args, kwargs))
        return process

    monkeypatch.setattr(asyncio, "create_subprocess_exec", fake_create)

    async def scenario() -> None:
        session = await MineflayerProcessSession.launch(
            MineflayerLaunchConfig(),
            bridge_path=bridge,
            node_executable="node-test",
        )

        assert session.started.session_id == "session-1"
        assert session.process_returncode is None
        assert calls[0][0:2] == ("node-test", str(bridge))
        assert calls[0][-1]["stdin"] is asyncio.subprocess.PIPE
        assert calls[0][-1]["stdout"] is asyncio.subprocess.PIPE
        assert calls[0][-1]["stderr"] is None

    asyncio.run(scenario())


def test_send_effects_use_existing_target_local_protocol(monkeypatch, tmp_path: Path) -> None:
    bridge = tmp_path / "bridge.mjs"
    bridge.write_text("// fixture", encoding="utf-8")
    process = FakeProcess([started_line()])

    async def fake_create(*_args, **_kwargs):
        return process

    monkeypatch.setattr(asyncio, "create_subprocess_exec", fake_create)

    async def scenario() -> None:
        session = await MineflayerProcessSession.launch(
            MineflayerLaunchConfig(),
            bridge_path=bridge,
        )
        await session.send_set_control(
            "action-forward",
            control="forward",
            state=True,
        )
        await session.send_clear_controls("action-stop")
        await session.send_equip_item(
            "action-equip",
            item_name="bread",
        )
        await session.send_consume_held("action-consume")
        await session.send_look(
            "action-look",
            yaw=1.5,
            pitch=0.0,
        )
        await session.send_attack_entity(
            "action-attack",
            entity_id=7,
        )
        await session.send_observe()

        assert [json.loads(value) for value in process.stdin.writes] == [
            {
                "type": "effect",
                "action_id": "action-forward",
                "effect": "set_control",
                "control": "forward",
                "state": True,
            },
            {
                "type": "effect",
                "action_id": "action-stop",
                "effect": "clear_controls",
            },
            {
                "type": "effect",
                "action_id": "action-equip",
                "effect": "equip_item",
                "item_name": "bread",
            },
            {
                "type": "effect",
                "action_id": "action-consume",
                "effect": "consume_held",
            },
            {
                "type": "effect",
                "action_id": "action-look",
                "effect": "look",
                "yaw": 1.5,
                "pitch": 0.0,
            },
            {
                "type": "effect",
                "action_id": "action-attack",
                "effect": "attack_entity",
                "entity_id": 7,
            },
            {"type": "observe"},
        ]
        assert process.stdin.drain_count == 7

    asyncio.run(scenario())


def test_receive_decodes_next_message_with_session_provenance(
    monkeypatch,
    tmp_path: Path,
) -> None:
    bridge = tmp_path / "bridge.mjs"
    bridge.write_text("// fixture", encoding="utf-8")
    process = FakeProcess([started_line(), observation_line()])

    async def fake_create(*_args, **_kwargs):
        return process

    monkeypatch.setattr(asyncio, "create_subprocess_exec", fake_create)

    async def scenario() -> None:
        session = await MineflayerProcessSession.launch(
            MineflayerLaunchConfig(),
            bridge_path=bridge,
        )
        message = await session.receive()

        assert isinstance(message, MineflayerObservation)
        assert message.kind == "health"
        assert message.provenance.reference == "session-1:1"

    asyncio.run(scenario())


def test_eof_is_explicit_and_does_not_invent_connection_outcome(
    monkeypatch,
    tmp_path: Path,
) -> None:
    bridge = tmp_path / "bridge.mjs"
    bridge.write_text("// fixture", encoding="utf-8")
    process = FakeProcess([started_line()])

    async def fake_create(*_args, **_kwargs):
        return process

    monkeypatch.setattr(asyncio, "create_subprocess_exec", fake_create)

    async def scenario() -> None:
        session = await MineflayerProcessSession.launch(
            MineflayerLaunchConfig(),
            bridge_path=bridge,
        )
        with pytest.raises(MineflayerProcessEnded, match="stdout ended"):
            await session.receive()

    asyncio.run(scenario())


def test_launch_fails_before_spawn_when_bridge_path_is_missing(tmp_path: Path) -> None:
    async def scenario() -> None:
        with pytest.raises(MineflayerProcessStartError, match="bridge does not exist"):
            await MineflayerProcessSession.launch(
                MineflayerLaunchConfig(),
                bridge_path=tmp_path / "missing.mjs",
            )

    asyncio.run(scenario())


def test_invalid_first_message_terminates_child_without_retry(
    monkeypatch,
    tmp_path: Path,
) -> None:
    bridge = tmp_path / "bridge.mjs"
    bridge.write_text("// fixture", encoding="utf-8")
    bad = (
        json.dumps(
            {
                "type": "observation",
                "session_id": "session-1",
                "seq": 0,
                "kind": "health",
                "snapshot": {
                    "health": 12,
                    "food": 7,
                    "food_saturation": 5,
                    "oxygen_level": 20,
                    "position": {"x": 1, "y": 64, "z": 2},
                    "time": None,
                    "inventory": [],
                    "nearby_entities": [],
                    "nearby_entities_coverage": {
                        "source_scope": "mineflayer_entity_registry",
                        "max_distance": 16,
                        "max_entities": 16,
                        "candidate_count": 0,
                        "truncated": False,
                    },
                },
            }
        )
        + "\n"
    ).encode()
    process = FakeProcess([bad])
    launch_count = 0

    async def fake_create(*_args, **_kwargs):
        nonlocal launch_count
        launch_count += 1
        return process

    monkeypatch.setattr(asyncio, "create_subprocess_exec", fake_create)

    async def scenario() -> None:
        with pytest.raises(ValueError, match="first bridge message"):
            await MineflayerProcessSession.launch(
                MineflayerLaunchConfig(),
                bridge_path=bridge,
            )

        assert launch_count == 1
        assert process.terminated is True
        assert process.wait_count == 1

    asyncio.run(scenario())


def test_clean_shutdown_sends_one_shutdown_and_waits(
    monkeypatch,
    tmp_path: Path,
) -> None:
    bridge = tmp_path / "bridge.mjs"
    bridge.write_text("// fixture", encoding="utf-8")
    process = ShutdownProcess([started_line()], 2, queued_line=observation_line())

    async def fake_create(*_args, **_kwargs):
        return process

    monkeypatch.setattr(asyncio, "create_subprocess_exec", fake_create)

    async def scenario() -> None:
        session = await MineflayerProcessSession.launch(
            MineflayerLaunchConfig(),
            bridge_path=bridge,
        )
        assert session.shutdown_receipt is None
        returncode = await session.shutdown()

        assert returncode == 0
        receipt = session.shutdown_receipt
        assert receipt is not None and receipt.session_id == "session-1"
        assert (receipt.ack_seq, receipt.connection_end_seq) == (2, 3)
        assert receipt.stdin_close_requested and receipt.stdout_eof
        assert receipt.exit_code == 0 and not receipt.fallback_attempted
        assert await session.shutdown() == 0 and session.shutdown_receipt is receipt
        assert [json.loads(value) for value in process.stdin.writes] == [
            {"type": "shutdown"}
        ]
        assert process.stdin.closed
        assert process.wait_count == 1
        assert process.terminated is False

    asyncio.run(scenario())

def test_unconfirmed_shutdown_does_not_mint_terminal_receipt(monkeypatch, tmp_path: Path):
    bridge = tmp_path / "bridge.mjs"
    bridge.write_text("// fixture", encoding="utf-8")
    process = FakeProcess([started_line()])

    async def fake_create(*_args, **_kwargs):
        return process

    monkeypatch.setattr(asyncio, "create_subprocess_exec", fake_create)

    async def scenario():
        from adapters.mineflayer.process_session import MineflayerProcessError
        session = await MineflayerProcessSession.launch(MineflayerLaunchConfig(), bridge_path=bridge)
        with pytest.raises(MineflayerProcessError):
            await session.shutdown()
        assert session.shutdown_receipt is None
    asyncio.run(scenario())


@pytest.mark.parametrize("variant", ["disconnected", "no-end", "trailing"])
def test_abnormal_disconnect_requires_actual_stream_end_and_owned_process_join(monkeypatch, tmp_path, variant):
    from adapters.mineflayer.process_session import NativeDisconnectReceipt
    from adapters.mineflayer.python_protocol import MineflayerConnectionEnd

    async def scenario():
        bridge = tmp_path / "bridge.mjs"
        bridge.write_text("// fixture")
        lines = [started_line()]
        if variant != "no-end":
            lines.append(terminal_connection_end(1))
        if variant == "trailing":
            lines.append(shutdown_ack(2))
        process = FakeProcess(lines)

        async def spawn(*a, **kw):
            return process

        monkeypatch.setattr(asyncio, "create_subprocess_exec", spawn)
        native = await MineflayerProcessSession.launch(MineflayerLaunchConfig(
            host="127.0.0.1", port=25565, username="RelayFixture"), bridge_path=bridge)
        if variant != "no-end":
            end = await native.receive()
            assert isinstance(end, MineflayerConnectionEnd)
        else:
            with pytest.raises(MineflayerProcessEnded):
                await native.receive()
        assert native.disconnect_receipt is None and native.shutdown_receipt is None
        process.returncode = 3
        assert await native.terminate() == 3
        assert native.shutdown_receipt is None
        if variant == "disconnected":
            receipt = native.disconnect_receipt
            assert receipt == NativeDisconnectReceipt("session-1", 1, True, True, 3)
            assert process.stdin.closed and process.wait_count > 0
        else:
            assert native.disconnect_receipt is None

    asyncio.run(scenario())


def test_actual_owned_child_disconnect_terminal_reap_and_eof(tmp_path):
    import sys

    async def scenario():
        bridge = tmp_path / "terminal_fixture.py"
        bridge.write_text("import sys\nsys.stdout.buffer.write(" + repr(started_line() + terminal_connection_end(1))
                          + ")\nsys.stdout.flush()\nsys.exit(3)\n")
        session = await MineflayerProcessSession.launch(MineflayerLaunchConfig(
            host="127.0.0.1", port=25565, username="RelayFixture"),
            node_executable=sys.executable, bridge_path=bridge)
        assert (await session.receive()).seq == 1
        # The real child may already exit or be signalled while exiting;
        # we attest its actual status only, not a synthetic clean shutdown.
        code = await session.terminate()
        assert session.shutdown_receipt is None and session.process_returncode == code
        receipt = session.disconnect_receipt
        assert receipt is not None and receipt.session_id == "session-1"
        assert receipt.connection_end_seq == 1 and receipt.exit_code == code
        assert receipt.stdin_closed and receipt.stdout_eof

    asyncio.run(scenario())
