"""No server, local socket, credentials, model, or real game connection."""

import asyncio
import json
import sqlite3
import sys
from contextlib import asynccontextmanager

import pytest

from adapters.mineflayer.v02_effects import EffectJournal
from adapters.mineflayer.v02_live import LiveBody
from relay_v02 import cli
from relay_v02.console import app_for
from relay_v02.minecraft_dev import DevStartup
from relay_v02.plugins import PaperUnavailable, Ref
from relay_v02.storage import create
from test_v02_b1_budget_launch import write_config
from test_v02_console_login import http

BASE = (
    'directory="self"\nsoul="fixture"\nworld="minecraft_dev"\nbackend="mock"\n'
    '[minecraft_dev]\nisolated_dev=true\nport=25579\nusername="RelayDev"\n'
    'chat="receive"\noperations=[]\n'
)


def physical(path):
    write_config(path)
    path.write_text(
        'soul="fixture"\nworld="minecraft_dev"\n'
        + path.read_text()
        + '[minecraft_dev]\nisolated_dev=true\nport=25579\nusername="RelayDev"\n'
        'chat="reply_public"\noperations=["EAT","REST"]\n'
    )


@pytest.mark.parametrize(
    "before,after",
    [
        ("isolated_dev=true", "isolated_dev=false"),
        ("25579", "25565"),
        ("25579", "false"),
        ('"RelayDev"', '"bad name"'),
        ('"receive"', '"reply_public"'),  # no real Backend
        ('"receive"', '"off"'),  # no capabilities
        ('"receive"', '"send"'),
        ("operations=[]", 'operations=["EAT"]'),
        ("operations=[]", 'operations=["REST","REST"]'),
        ("operations=[]", 'operations=["MOVE"]'),
        ("operations=[]", 'operations=["CHAT"]'),
        ("operations=[]", 'operations=[["EAT"]]'),
        ("operations=[]", "operations=[]\nreflex=true"),
        ("operations=[]", 'operations=[]\nhost="other"'),
        ('world="minecraft_dev"', 'world="minecraft_observe"'),
        ('world="minecraft_dev"', 'world="mock"'),
        ("operations=[]", "operations=[]\n[minecraft_observe]"),
    ],
)
def test_dev_target_fails_closed(tmp_path, before, after):
    path = tmp_path / "relay.toml"
    path.write_text(BASE.replace(before, after))
    with pytest.raises(ValueError):
        cli.config(path, False)


def test_physical_provision_only_at_create_and_no_unarmed_start(tmp_path, monkeypatch):
    path = tmp_path / "relay.toml"
    physical(path)
    calls = []

    async def record(*args, **kwargs):
        calls.append((args, kwargs))

    monkeypatch.setattr(cli, "launch", record)
    monkeypatch.setattr(sys, "argv", ["relay", "create", "--config", str(path)])
    assert cli.main() == 0 and not calls
    root, _, _, _, world, _, _, _, _ = cli.config(path, False)
    body = world.body(root)
    assert body.config.chat == "reply_public" and body.operations == frozenset({"EAT", "REST"})
    assert body.config.host == "127.0.0.1" and body.config.port == 25579
    assert isinstance(body.journal, EffectJournal) and body.journal.ready()
    assert body.journal.path == root / "world.sqlite3"
    assert body.journal.path.stat().st_mode & 0o777 == 0o600
    monkeypatch.setattr(sys, "argv", ["relay", "start", "--config", str(path)])
    assert cli.main() == 1 and not calls
    monkeypatch.setattr(
        sys, "argv", ["relay", "start", "--config", str(path), "--arm-isolated-dev"]
    )
    assert cli.main() == 0 and len(calls) == 1 and calls[0][1]["arm_isolated_dev"] is True
    ref = Ref(body.journal.self_id, "runtime", "run", "req")
    body.journal.reserve(ref, "native", "forward")
    with pytest.raises(ValueError, match="unresolved"):
        world.body(root)
    with pytest.raises(FileExistsError):
        world.provision(root, ref.self_id)
    assert not body.journal.ready()


def test_missing_or_foreign_physical_journal_never_recreated_by_start(tmp_path):
    path = tmp_path / "relay.toml"
    physical(path)
    root, _, _, _, world, _, _, _, _ = cli.config(path, False)
    create(root, "fixture", [])
    with pytest.raises(sqlite3.Error):
        world.body(root)
    assert not (root / "world.sqlite3").exists()
    EffectJournal.create(root / "world.sqlite3", "other")
    with pytest.raises(ValueError, match="journal"):
        world.body(root)


def test_one_armed_dev_session_never_restarts_on_loss(tmp_path, monkeypatch):
    path = tmp_path / "relay.toml"
    path.write_text(BASE)
    root, _, _, _, world, _, backend, _, _ = cli.config(path, False)
    assert world == DevStartup(25579, "RelayDev", frozenset(), "receive")
    create(root, "fixture", [])
    calls = []
    handler = None

    @asynccontextmanager
    async def endpoint(_, f):
        nonlocal handler
        handler = f
        yield

    async def start(_, backend, body, *args, **kwargs):
        calls.append(body)
        assert isinstance(body, LiveBody) and body.journal is None
        assert body.config.chat == "receive" and not body.operations
        assert (await handler({"op": "restart"}))["reason"] == "LOCAL_DEV_START_REQUIRED"
        raise PaperUnavailable("scripted, before any connection")

    monkeypatch.setattr(cli, "endpoint", endpoint)
    monkeypatch.setattr(cli, "start", start)
    with pytest.raises(ValueError, match="not armed"):
        asyncio.run(cli.launch(root, 60, world, backend=backend))
    with pytest.raises(PaperUnavailable):
        asyncio.run(cli.launch(root, 60, world, backend=backend, arm_isolated_dev=True))
    assert len(calls) == 1 and not (root / "world.sqlite3").exists()


@pytest.mark.parametrize("operation", ["start", "restart"])
def test_console_cannot_arm_a_dev_start(tmp_path, operation):
    app = app_for(tmp_path / "self", tmp_path / "relay.toml", 8765, local_start_only=True)
    capture = []
    code, _ = asyncio.run(
        http(app, "/api/self/" + operation, form={}, scheme="http", capture=capture)
    )
    assert code == 200
    assert json.loads(b"".join(capture)) == dict(
        status="REJECTED", reason="LOCAL_DEV_START_REQUIRED"
    )
