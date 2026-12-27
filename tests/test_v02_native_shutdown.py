"""Exercise the real process/CLI stop path with a Node stdio child, no server or model."""

import asyncio
import json
import shutil
from contextlib import asynccontextmanager

import pytest

from adapters.mineflayer.process_session import (
    MineflayerProcessEnded,
    MineflayerProcessError,
    MineflayerProcessSession,
)
from adapters.mineflayer.python_protocol import MineflayerLaunchConfig
from adapters.mineflayer.v02_live import LiveBody
from adapters.mineflayer.v02_move import MoveJournal
from relay_v02 import cli
from relay_v02.plugins import MockBackend
from relay_v02.runtime import start
from relay_v02.storage import create, restore
from test_mineflayer_process_session import started_line
from test_v02_b2_observe import line

NODE = shutil.which("node")
pytestmark = pytest.mark.skipif(NODE is None, reason="requires local Node, not Minecraft")
CONFIG = MineflayerLaunchConfig(port=25579, username="NativeStopTest", version="1.21.8")

# Commands travel over real child stdio. This peer sends the final connection row
# only when actual stdin EOF arrives, so a successful case must close the parent pipe.
_NODE_FIXTURE = r"""
import fs from 'node:fs'
import readline from 'node:readline'
const [mode, path, started, spawn, backlog] = FIXTURE_ARGS
let seq = 3
const send = (type, fields = {}, session_id = started.session_id) => {
  process.stdout.write(JSON.stringify({type, session_id, seq: seq++, ...fields}) + '\n')
}
const reader = readline.createInterface({input: process.stdin, crlfDelay: Infinity})
reader.on('line', wire => {
  fs.appendFileSync(path, wire + '\n')
  if (JSON.stringify(JSON.parse(wire)) !== '{"type":"shutdown"}') {
    process.exitCode = 19
    reader.close()
    process.stdin.destroy()
    return
  }
  if (mode === 'no_ack') {
    reader.close()
    process.stdin.destroy()
    return
  }
  if (mode === 'stalled_ack') return
  process.stdout.write(JSON.stringify(backlog) + '\n')
  if (mode === 'end_first') {
    send('connection_end', {reason: 'fixture'})
    return
  }
  if (mode === 'bad_sequence') ++seq
  send('shutdown_ack', {}, mode === 'foreign_ack' ? 'other-native' : started.session_id)
  if (mode === 'duplicate_ack') send('shutdown_ack')
  reader.close()
  process.stdin.once('end', () => {
    if (mode === 'hang_after_ack') { setInterval(() => {}, 500); return }
    if (mode !== 'missing_connection_end') send('connection_end', {reason: 'fixture'})
    if (mode === 'hang_after_eof') {
      process.stdout.write('', () => fs.closeSync(1))
      setInterval(() => {}, 500)
    }
    if (mode === 'nonzero') process.exitCode = 7
  })
  process.stdin.resume()
})
process.stdout.write(JSON.stringify(started) + '\n' + JSON.stringify(spawn) + '\n')
"""


def fixture(tmp_path, mode):
    started = json.loads(started_line())
    started["config"].update(port=CONFIG.port, username=CONFIG.username, version=CONFIG.version)
    spawn = json.loads(line(1, "spawn", health=20, food=20))
    spawn["snapshot"]["actor"] = {"entity_id": 27, "spawn_seq": 1}
    backlog = json.loads(line(2, "health", health=20, food=20))
    backlog["snapshot"]["actor"] = spawn["snapshot"]["actor"]
    trace = tmp_path / "native-commands.jsonl"
    path = tmp_path / "native-stop.mjs"
    path.write_text(_NODE_FIXTURE.replace(
        "FIXTURE_ARGS", json.dumps([mode, str(trace), started, spawn, backlog])
    ))
    return path, trace


def report(capsys):
    events = [json.loads(row) for row in capsys.readouterr().err.splitlines()
              if row.startswith('{"event":"native_stop"')]
    (result,) = events
    return result


@pytest.mark.parametrize(
    ("mode", "message", "ack", "stdin", "end", "eof", "status", "fallback"),
    [
        ("normal", None, 3, True, 4, True, 0, False),
        ("no_ack", "without shutdown ACK", None, False, None, True, 0, False),
        ("foreign_ack", "session_id changed", None, False, None, False, None, True),
        ("bad_sequence", "sequence mismatch", None, False, None, False, None, True),
        ("duplicate_ack", "duplicate Mineflayer shutdown ACK", 3, True, None, False, None, None),
        ("end_first", "disconnected before shutdown ACK", None, False, 3, False, None, True),
        ("missing_connection_end", "connection end unconfirmed", 3, True, None, True, 0, False),
        ("nonzero", "did not exit cleanly", 3, True, 4, True, 7, False),
        ("stalled_ack", "timed out at ack", None, False, None, False, -15, True),
        ("hang_after_ack", "timed out at stdout", 3, True, None, False, -15, True),
        ("hang_after_eof", "timed out at exit", 3, True, 4, True, -15, True),
    ],
)
def test_shutdown_receives_and_reports_each_stage(
    tmp_path, capsys, mode, message, ack, stdin, end, eof, status, fallback
):
    path, trace = fixture(tmp_path, mode)

    async def scenario():
        child = await MineflayerProcessSession.launch(CONFIG, bridge_path=path, node_executable=NODE)
        try:
            assert (await child.receive()).seq == 1
            if message is None:
                assert await child.shutdown() == await child.shutdown() == 0
            else:
                try:
                    with pytest.raises((MineflayerProcessError, ValueError), match=message):
                        await child.shutdown(timeout_s=0.25 if mode in (
                            "stalled_ack", "hang_after_ack", "hang_after_eof"
                        ) else 2)
                finally:
                    with pytest.raises(MineflayerProcessError, match="already attempted"):
                        await child.shutdown()
            assert child.process_returncode is not None
        finally:
            if child.process_returncode is None:
                await child.terminate()

    asyncio.run(scenario())
    assert trace.read_text().splitlines() == ['{"type":"shutdown"}']
    result = report(capsys)
    assert result["session_id"] == "session-1"
    assert (result["ack_seq"], result["stdin_close_requested"]) == (ack, stdin)
    assert (result["connection_end_seq"], result["stdout_eof"]) == (end, eof)
    assert result["status"] == ("CLEAN" if message is None else "HOLD")
    if status is not None:
        assert result["exit_code"] == status
    if fallback is not None:
        assert result["fallback_attempted"] is fallback


def test_reader_and_sends_cannot_reenter_stop(tmp_path, capsys):
    path, trace = fixture(tmp_path, "stalled_ack")

    async def scenario():
        child = await MineflayerProcessSession.launch(CONFIG, bridge_path=path, node_executable=NODE)
        assert (await child.receive()).seq == 1
        stop = asyncio.create_task(child.shutdown(timeout_s=0.25))
        await asyncio.sleep(0)
        with pytest.raises(MineflayerProcessError, match="owned or closed"):
            await child.receive()
        with pytest.raises(MineflayerProcessError, match="shutdown has started"):
            await child.send_observe()
        with pytest.raises(MineflayerProcessError, match="already attempted"):
            await child.shutdown()
        with pytest.raises(MineflayerProcessEnded, match="timed out at ack"):
            await stop

    asyncio.run(scenario())
    assert trace.read_text().splitlines() == ['{"type":"shutdown"}']
    assert report(capsys)["status"] == "HOLD"


@pytest.mark.parametrize("mode", ["normal", "no_ack", "missing_connection_end"])
def test_relay_start_shutdown_only_saves_after_clean_native_stop(
    tmp_path, monkeypatch, capsys, mode
):
    path, trace = fixture(tmp_path, mode)
    root = tmp_path / "self"
    create(root, "fixture", [])
    config = tmp_path / "relay.toml"
    config.write_text(
        'directory="self"\nworld="minecraft_observe"\nbackend="mock"\n'
        '[minecraft_observe]\nisolated_dev=true\n'
        'port=25579\nusername="NativeStopTest"\n'
    )
    body = []
    stop_request = None
    original = cli._new_world

    def world(options):
        adapter = original(options)
        assert adapter.config == CONFIG
        adapter.bridge_path, adapter.node_executable = path, NODE
        body.append(adapter)
        return adapter

    @asynccontextmanager
    async def endpoint(_, handler):
        def on_active(session):
            nonlocal stop_request
            assert session.perception.sequence == 1

            async def shutdown():
                # Demonstrate that a blocking normal read exists before the real
                # Runtime joins it and hands its pipe to the terminal reader.
                async with asyncio.timeout(1):
                    while not body[-1]._reading:
                        await asyncio.sleep(0)
                return await handler({"op": "shutdown"})

            stop_request = asyncio.create_task(shutdown())

        monkeypatch.setattr(cli, "active", on_active)
        try:
            yield
        finally:
            assert stop_request is not None
            assert (await stop_request)["status"] == "ACCEPTED"

    @asynccontextmanager
    async def no_control_socket(*_):
        yield

    monkeypatch.setattr(cli, "_new_world", world)
    monkeypatch.setattr(cli, "endpoint", endpoint)
    monkeypatch.setattr(cli, "runtime_window", no_control_socket)
    monkeypatch.setattr("sys.argv", ["relay", "start", "--config", str(config)])
    expected = mode == "normal"
    assert cli.main() == (0 if expected else 1)
    assert len(body) == 1 and body[-1].restart_safe == expected
    assert restore(root).generation == (2 if expected else 1)
    assert trace.read_text().splitlines() == ['{"type":"shutdown"}']
    assert report(capsys)["status"] == ("CLEAN" if expected else "HOLD")


@pytest.mark.parametrize("mode", ["normal", "no_ack"])
def test_stage_c_live_body_uses_the_same_terminal_reader(tmp_path, capsys, mode):
    path, trace = fixture(tmp_path, mode)
    root = tmp_path / "self"
    self_id = create(root, "fixture", [])
    body = LiveBody(
        CONFIG, journal=MoveJournal.create(root / "world.sqlite3", self_id),
        operations=frozenset({"REST"}), bridge_path=path, node_executable=NODE,
    )

    async def scenario():
        stop = asyncio.Event()
        await start(root, MockBackend(), body, stop, lambda _: stop.set())

    expected = mode == "normal"
    if expected:
        asyncio.run(scenario())
    else:
        with pytest.raises(ConnectionError, match="without shutdown ACK"):
            asyncio.run(scenario())
    assert body.restart_safe == expected
    assert restore(root).generation == (2 if expected else 1)
    assert trace.read_text().splitlines() == ['{"type":"shutdown"}']
    assert report(capsys)["status"] == ("CLEAN" if expected else "HOLD")
