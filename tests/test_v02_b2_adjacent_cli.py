"""Unarmed refusal and ordinary armed startup, using no real IPC, game, or model."""

import asyncio
import sys
from contextlib import asynccontextmanager
from dataclasses import replace
from unittest.mock import AsyncMock

import pytest

from relay_v02 import cli
from relay_v02.llama_profile import llama_profile_preparation
from test_v02_a2 import until
from test_v02_b1_compact_select import Recording, observed
from test_v02_b1_stop import events
from test_v02_b2_adjacent import CONFIGURED, StepChild, script
from test_v02_b2_move import rows
from test_v02_b4_dev_launch import physical


def adjacent(path):
    physical(path)
    path.write_text(
        path.read_text().replace("RelayDev", CONFIGURED.username)
        .replace("select_seconds = 1", "select_seconds = 0.2")
        .replace(
            'chat="reply_public"\noperations=["EAT","REST"]',
            'chat="off"\noperations=["MOVE"]\nmove="adjacent_once"',
        )
    )


@pytest.mark.parametrize(
    "old,new",
    [
        ('move="adjacent_once"', ''), ('"adjacent_once"', '"shelter"'),
        ('"adjacent_once"', 'true'), ('"MOVE"', '"EAT"'), ('"MOVE"', '"MOVE","MOVE"'),
        ('"MOVE"', ''), ('"MOVE"', '"START"'), ('isolated_dev=true', 'isolated_dev=false'),
        ('"adjacent_once"', '"adjacent_once"\ntarget=[0,64,0]'),
        ('"llama_cpp"', '"mock"'), ('[llama_cpp.budget]', '[absent]'),
        ('[llama_cpp.profile]', '[absent]'),
    ],
)
def test_step_requires_matching_explicit_settings(tmp_path, old, new):
    path = tmp_path / "relay.toml"
    adjacent(path)
    assert old in path.read_text()
    path.write_text(path.read_text().replace(old, new))
    with pytest.raises(ValueError):
        cli.config(path, False)


def test_ordinary_startup_arms_one_local_observed_step(tmp_path, monkeypatch):
    path = tmp_path / "relay.toml"
    adjacent(path)
    monkeypatch.setattr(sys, "argv", ["relay", "create", "--config", str(path)])
    assert cli.main() == 0
    root, _, _, _, world, _, _, _, _ = cli.config(path, False)
    body = world.body(root)
    assert body.config == CONFIGURED and body.operations == frozenset({"MOVE"})
    journal = body.journal
    child = StepChild(journal, "ok")
    script(monkeypatch, child)
    state = []
    measure = AsyncMock(return_value=observed())
    manage = None

    class Backend(Recording):
        def __init__(self, *args):
            super().__init__()

    @asynccontextmanager
    async def endpoint(path, handler):
        nonlocal manage
        manage = handler
        yield

    def active(session):
        async def finish():
            try:
                await until(lambda: events(session, "RUN_ENDED"))
                state.append((
                    session.budgets.select.max_input_chars,
                    events(session, "RUN_ENDED"),
                    session.execution.cognition.backend.inputs,
                ))
            finally:
                await manage({"op": "shutdown"})

        asyncio.create_task(finish())

    monkeypatch.setattr(cli, "LlamaBackend", Backend)
    monkeypatch.setattr(cli, "endpoint", endpoint)
    monkeypatch.setattr(cli, "runtime_window", None)
    monkeypatch.setattr(cli, "active", active)
    monkeypatch.setattr(
        cli,
        "llama_profile_preparation",
        lambda *a, **kw: replace(llama_profile_preparation(*a, **kw), measure=measure),
    )
    command = ["relay", "start", "--config", str(path)]
    monkeypatch.setattr(sys, "argv", command)
    assert cli.main() == 1
    assert manage is None and not child.sent and not rows(journal.path)
    measure.assert_not_awaited()
    monkeypatch.setattr(sys, "argv", [*command, "--arm-isolated-dev"])
    assert cli.main() == 0
    measure.assert_awaited_once()
    [(limit, [ended], [prompt])] = state
    assert len(prompt) <= limit == 487
    assert ended["reason"] == "OBSERVED_ARRIVAL" and ended["target"] == "step:2"
    assert len(child.readers) == 1 and child.sent == ["start", "stop"]
    [(_, status, _)] = rows(journal.path)
    assert status == "NATIVE_MOVE_SETTLED" and journal.ready()
