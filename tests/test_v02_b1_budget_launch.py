"""Configured B1 path through the normal CLI, prepared Profile, and Runtime."""

import asyncio
import json
import sys
from contextlib import asynccontextmanager
from dataclasses import replace
from unittest.mock import AsyncMock

import pytest

from relay_v02 import cli
from relay_v02.budget import BudgetTargets
from relay_v02.chat import Speech
from relay_v02.llama_profile import llama_profile_preparation
from relay_v02.profile import Measurements, Sample
from relay_v02.runtime import start
from relay_v02.storage import create
from test_v02_a2 import until
from test_v02_b1_llama_profile import RIG
from test_v02_b4_chat import ChatBody, TraceChat, events

TARGETS = "select_seconds = 1\nthink_seconds = 2\nthink_output_tokens = 30\n"
MEASURED = Measurements(
    500, ("A", "B"), (Sample("SELECT", 3000, 200, 10), Sample("THINK", 2500, 50, 10),
                         Sample("QUESTION", 3000, 100, 10),
                         Sample("STRUCTURED_QUESTION", 2000, 200, 5000)), 1000
)


def write_config(path, targets=TARGETS, *, profile=True):
    source = (
        'directory = "self"\nbackend = "llama_cpp"\nbackup_daily = false\n'
        '[llama_cpp]\nendpoint = "http://127.0.0.1:18194"\nmodel = "fixture"\n'
    )
    if targets is not None:
        source += "[llama_cpp.budget]\n" + targets
    if profile:
        source += (
            '[llama_cpp.profile]\ndirectory = "profiles"\n[llama_cpp.profile.rig]\n'
            + "".join(f"{key} = {json.dumps(value)}\n" for key, value in RIG.items())
        )
    path.write_text(source)


@pytest.mark.parametrize(
    "targets,profile",
    [
        (TARGETS, False),
        (TARGETS + "extra = 1\n", True),
        (TARGETS.replace("think_seconds = 2\n", ""), True),
        (TARGETS.replace("select_seconds = 1", "select_seconds = inf"), True),
        (TARGETS.replace("select_seconds = 1", 'select_seconds = "1"'), True),
        (TARGETS.replace("think_seconds = 2", "think_seconds = 0"), True),
        (TARGETS.replace("think_output_tokens = 30", "think_output_tokens = true"), True),
        (TARGETS.replace("think_output_tokens = 30", "think_output_tokens = 30.0"), True),
    ],
)
def test_budget_configuration_fails_closed(tmp_path, targets, profile):
    cfg = tmp_path / "relay.toml"
    write_config(cfg, targets, profile=profile)
    with pytest.raises(ValueError, match=r"llama_cpp\.budget"):
        cli.config(cfg, creating=False)


@pytest.mark.parametrize("opt_in", [True, False])
def test_normal_cli_applies_and_reports_opted_in_budgets(tmp_path, monkeypatch, capsys, opt_in):
    root = tmp_path / "self"
    create(root, "fixture", [])
    cfg = tmp_path / "relay.toml"
    write_config(cfg, TARGETS if opt_in else None)
    trace = []
    measure = AsyncMock(return_value=MEASURED)

    class Backend(TraceChat):
        reservation = "no reply"
        timeouts = []

        async def connect(self):
            trace.append("backend")
            await super().connect()

        def begin_reply(self, request, *, max_tokens=None):
            self.reservation = max_tokens
            return super().begin_reply(request, max_tokens=max_tokens)

    class Body(ChatBody):
        async def connect(self, *args):
            assert len(list((tmp_path / "profiles").glob("*.json"))) == 1
            trace.append("body")
            return await super().connect(*args)

    backend, body = Backend(choose="CHAT"), Body()
    manage = None
    original_active = cli.active

    @asynccontextmanager
    async def control_endpoint(_, handler):
        nonlocal manage
        manage = handler
        yield

    def active(session):
        original_active(session)
        original_infer = session.execution.cognition._infer

        async def trace_infer(*args, **kwargs):
            backend.timeouts.append(kwargs.get("timeout"))
            return await original_infer(*args, **kwargs)

        session.execution.cognition._infer = trace_infer

        async def drive():
            try:
                body.say(Speech(1, "手伝える？", "A", "A"))
                await until(lambda: events(session, "RUN_ENDED"))
                trace.append(events(session, "RUN_ENDED")[0]["reason"])
            finally:
                await manage({"op": "shutdown"})

        asyncio.create_task(drive())

    monkeypatch.setattr(cli, "LlamaBackend", lambda *args: backend)
    monkeypatch.setattr(cli, "_new_world", lambda _: body)
    monkeypatch.setattr(cli, "endpoint", control_endpoint)
    monkeypatch.setattr(cli, "runtime_window", None)
    monkeypatch.setattr(cli, "active", active)
    monkeypatch.setattr(
        cli,
        "llama_profile_preparation",
        lambda *args, **kwargs: replace(
            llama_profile_preparation(*args, **kwargs), measure=measure
        ),
    )
    monkeypatch.setattr(sys, "argv", ["relay", "start", "--config", str(cfg)])

    assert cli.main() == 0
    assert trace == ["backend", "body", "CHAT_SENT"]
    measure.assert_awaited_once()
    assert backend.reservation == (30 if opt_in else None)
    assert backend.timeouts == ([1, 2] if opt_in else [None, None])
    active_json = json.loads(capsys.readouterr().out.splitlines()[0])
    assert active_json["status"] == "ACTIVE"
    if opt_in:
        assert active_json["cognition_budgets"] == {
            "select": {"max_input_chars": 3000, "max_inference_time": 1, "max_output_tokens": 1},
            "think": {"max_input_chars": 2500, "max_inference_time": 2, "max_output_tokens": 30},
            "question": {"max_input_chars": 3000, "max_inference_time": 2, "max_output_tokens": 30},
            "structured_question": {"max_input_chars": 2000, "max_inference_time": 20,
                                    "max_output_tokens": 512},
        }
    else:
        assert "cognition_budgets" not in active_json


def test_budget_evidence_failure_never_connects_world(tmp_path):
    root = tmp_path / "self"
    create(root, "fixture", [])
    under_target = replace(
        llama_profile_preparation(tmp_path / "profiles", RIG),
        measure=AsyncMock(return_value=MEASURED),
    )

    class NoConnect(ChatBody):
        async def connect(self, *args):
            pytest.fail("WorldBody connected despite insufficient budget evidence")

    async def case():
        for preparation, error in ((under_target, "insufficient observed"), (None, "require")):
            backend = TraceChat()
            with pytest.raises(ValueError, match=error):
                await start(
                    root,
                    backend,
                    NoConnect(),
                    asyncio.Event(),
                    pytest.fail,
                    profile_preparation=preparation,
                    budget_targets=BudgetTargets(
                        select_seconds=0.001, think_seconds=2, think_output_tokens=30
                    ),
                )
            assert not backend.connected

    asyncio.run(case())
