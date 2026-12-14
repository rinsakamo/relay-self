"""B2 remains an explicit no-effects, no-GPU launcher selection."""

import asyncio
from contextlib import asynccontextmanager
from types import SimpleNamespace

import pytest

from adapters.mineflayer.v02_observe import MineflayerObservationBody
from relay_v02 import cli
from relay_v02.plugins import MockBackend
from relay_v02.storage import create

BASE = (
    'directory = "isolated-self"\n'
    'world = "minecraft_observe"\n'
    'backend = "mock"\n'
    'soul = "fixture"\n'
    "[minecraft_observe]\n"
    'isolated_dev = true\nport = 25579\nusername = "RelayObserve"\n'
)


@pytest.mark.parametrize(
    ("old", "new"),
    [
        ("isolated_dev = true", "isolated_dev = false"),
        ("isolated_dev = true", 'isolated_dev = "true"'),
        ("port = 25579", "port = 25565"),
        ("port = 25579", "port = 65536"),
        ("port = 25579", "port = true"),
        ('username = "RelayObserve"', 'username = "not the bot"'),
        ('username = "RelayObserve"', 'username = "RelayObserve"\nhost = "example.invalid"'),
        ('backend = "mock"', 'backend = "llama_cpp"'),
        ('world = "minecraft_observe"', 'world = "mock"'),
    ],
)
def test_observation_target_must_be_explicit_and_isolated(tmp_path, old, new):
    config = tmp_path / "relay.toml"
    config.write_text(BASE.replace(old, new))
    with pytest.raises(ValueError):
        cli.config(config, creating=False)


def test_cli_passes_only_the_requested_observation_configuration(monkeypatch, tmp_path):
    config = tmp_path / "relay.toml"
    config.write_text(BASE)
    calls = []

    async def fake_launch(root, interval, world, backup_options, *, backend, profile_preparation):
        calls.append((root, world, backend, profile_preparation))

    monkeypatch.setattr(cli, "launch", fake_launch)
    monkeypatch.setattr("sys.argv", ["relay", "create", "--config", str(config)])
    assert cli.main() == 0 and not calls
    monkeypatch.setattr("sys.argv", ["relay", "start", "--config", str(config)])
    assert cli.main() == 0
    ((root, world, backend, profile),) = calls
    assert root == tmp_path / "isolated-self"
    assert world == cli.ObservationStartup(25579, "RelayObserve")
    assert isinstance(backend, MockBackend) and profile is None


def test_launcher_restart_allocates_new_observation_body(monkeypatch, tmp_path):
    root = tmp_path / "self"
    create(root, "fixture", [])
    bodies = []
    handle = None

    @asynccontextmanager
    async def endpoint(_, handler):
        nonlocal handle
        handle = handler
        yield

    async def start(_, backend, body, stop, on_active, **kwargs):
        assert isinstance(backend, MockBackend)
        assert isinstance(body, MineflayerObservationBody)
        assert body.config.host == "127.0.0.1"
        assert body.config.port == 25579 and body.config.version == "1.21.8"
        assert body.config.username == "RelayObserve"
        bodies.append(body)
        on_active(SimpleNamespace(session_id=str(len(bodies))))
        operation = "restart" if len(bodies) == 1 else "shutdown"
        assert (await handle({"op": operation}))["status"] == "ACCEPTED"
        assert stop.is_set()

    monkeypatch.setattr(cli, "endpoint", endpoint)
    monkeypatch.setattr(cli, "start", start)
    monkeypatch.setattr(cli, "active", lambda _: None)
    asyncio.run(cli.launch(root, 60, cli.ObservationStartup(25579, "RelayObserve")))
    assert len(bodies) == 2 and bodies[0] is not bodies[1]
