import asyncio
import json
from pathlib import Path
from types import SimpleNamespace

import pytest

from adapters.mineflayer import process_session
from adapters.mineflayer.python_protocol import (
    MINEFLAYER_VERSION,
    MineflayerAdapterErrorMessage,
    MineflayerAdapterProtocolError,
    MineflayerLaunchConfig,
    MineflayerStreamDecoder,
)
from adapters.mineflayer.v02_observe import MineflayerObservationBody
from relay_v02.minecraft_dev import ObservationStartup, configured_world

HOST, PORT, NAME = "127.0.0.1", 25587, "SyntheticRelay"
CONFIG = MineflayerLaunchConfig(HOST, PORT, NAME, "1.21.8", auth="microsoft")
WIRE = {"host": HOST, "port": PORT, "username": NAME, "version": "1.21.8"}


def startup_line(config):
    return json.dumps({
        "type": "adapter_started", "session_id": "synthetic-native", "seq": 0,
        "mineflayer_version": MINEFLAYER_VERSION, "config": config,
    }) + "\n"


def test_auth_mode_end_to_end_config_and_wire_defaults():
    offline = MineflayerLaunchConfig(HOST, PORT, NAME, "1.21.8")
    assert offline.argv("bridge.mjs") == (
        "node", "bridge.mjs", "--host", HOST, "--port", str(PORT),
        "--username", NAME, "--version", "1.21.8",
    )
    assert CONFIG.argv("bridge.mjs") == (*offline.argv("bridge.mjs"), "--auth", "microsoft")
    assert MineflayerStreamDecoder().decode(startup_line(WIRE)).config == offline
    assert MineflayerStreamDecoder().decode(startup_line(dict(WIRE, auth="microsoft"))).config == CONFIG
    # Explicit but noncanonical offline is still a valid legacy config; the
    # actual Native parser emits the omitted shape for legacy argv.
    assert MineflayerStreamDecoder().decode(startup_line(dict(WIRE, auth="offline"))).config == offline
    for illegal in (dict(WIRE, auth="other"), dict(WIRE, auth="microsoft", port=25565),
                    dict(WIRE, auth="microsoft", username="example@email.invalid"),
                    dict(WIRE, auth="microsoft", password="secret"),
                    dict(WIRE, auth="microsoft", profilesFolder="/secret"),
                    dict(WIRE, auth="microsoft", uuid="synthetic")):
        with pytest.raises(MineflayerAdapterProtocolError):
            MineflayerStreamDecoder().decode(startup_line(illegal))
    observation = configured_world({"world": "minecraft_observe", "minecraft_observe": {
        "isolated_dev": True, "port": PORT, "username": NAME, "auth": "microsoft"
    }}, "mock")
    assert type(observation) is ObservationStartup and observation.native() == CONFIG
    dev = configured_world({"world": "minecraft_dev", "minecraft_dev": {
        "isolated_dev": True, "port": PORT, "username": NAME, "auth": "microsoft",
        "operations": ["MOVE"], "move": "observed_steps", "chat": "off",
    }, "llama_cpp": {"profile": {}, "budget": {}}}, "llama_cpp")
    assert dev.auth == "microsoft" and dev.native(move="observed_steps").auth == "microsoft"
    for kw in ({"port": 25565}, {"port": 80}, {"life_view": "paper_home_return_v1"}):
        kwargs = {"port": PORT, "username": NAME, "auth": "microsoft", **kw}
        with pytest.raises(ValueError):
            ObservationStartup(**kwargs)


class FakeProcess:
    def __init__(self, launch_config):
        self.stdin = SimpleNamespace(close=lambda: None)
        self.stdout = SimpleNamespace(readline=self.readline)
        self._line = startup_line(launch_config).encode()
        self.returncode = None

    async def readline(self):
        value, self._line = self._line, b""
        return value

    def terminate(self):
        self.returncode = -15

    def kill(self):
        self.returncode = -9

    async def wait(self):
        if self.returncode is None:
            self.returncode = 0
        return self.returncode


def test_authenticated_process_env_sanitized_and_attestation_must_match(monkeypatch, tmp_path: Path):
    bridge = tmp_path / "bridge.mjs"
    bridge.write_text("// fixture", encoding="utf-8")
    monkeypatch.setenv("DEBUG", "prismarine-auth")
    monkeypatch.setenv("NODE_OPTIONS", "--require=unsafe-fixture")
    monkeypatch.setenv("RELAY_MINECRAFT_AUTH_SERVER_PID", "42")
    captures = []
    fake = FakeProcess(dict(WIRE, auth="microsoft"))

    async def child(*args, **kwargs):
        captures.append(kwargs)
        return fake

    monkeypatch.setattr(process_session.asyncio, "create_subprocess_exec", child)

    async def run():
        session = await process_session.MineflayerProcessSession.launch(CONFIG, bridge_path=bridge)
        assert session.started.config == CONFIG
        assert captures[0]["env"]["RELAY_MINECRAFT_AUTH_SERVER_PID"] == "42"
        assert not captures[0]["env"].keys() & {"DEBUG", "NODE_OPTIONS", "NODE_DEBUG", "DEBUG_COLORS"}
        await session.terminate()
        assert session.process_returncode is not None

    asyncio.run(run())
    fake = FakeProcess(WIRE)  # Child attested legacy/offline mode.
    with pytest.raises(process_session.MineflayerProcessStartError, match="launch mismatch"):
        asyncio.run(process_session.MineflayerProcessSession.launch(CONFIG, bridge_path=bridge))
    assert fake.returncode is not None


def test_auth_required_observation_body_holds_and_reaps(monkeypatch):
    from adapters.mineflayer import v02_observe

    class Failed:
        started = SimpleNamespace(config=CONFIG, session_id="synthetic-native")
        process_returncode = None
        terminate_count = 0

        async def receive(self):
            return MineflayerAdapterErrorMessage("synthetic-native", 1, "MICROSOFT_AUTH_REQUIRED")

        async def terminate(self):
            self.terminate_count += 1
            self.process_returncode = 2
            return 2

    failed = Failed()

    async def launch(*_args, **_kwargs):
        return failed

    monkeypatch.setattr(v02_observe.MineflayerProcessSession, "launch", launch)
    body = MineflayerObservationBody(CONFIG, allow_respawn=True)
    assert body.startup_timeout_s == 30
    with pytest.raises(ConnectionError, match="MICROSOFT_AUTH_REQUIRED"):
        asyncio.run(body.connect("synthetic-self", "synthetic-session"))
    assert failed.terminate_count == 1
    assert body.restart_safe is True and body._first is None and not body._connected
    assert MineflayerObservationBody(MineflayerLaunchConfig()).startup_timeout_s == 8
