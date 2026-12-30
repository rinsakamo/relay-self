"""Ordinary CLI/profile admission and the transport's independent read bound."""

import asyncio
import json
import sys
from contextlib import asynccontextmanager
from dataclasses import replace
from unittest.mock import AsyncMock

from relay_v02 import cli, llama_backend
from relay_v02.llama_profile import llama_profile_preparation
from relay_v02.plugins import SurvivalWorld
from relay_v02.profile import Measurements, Sample
from relay_v02.storage import create
from test_v02_a2 import until
from test_v02_b1_budget_launch import write_config
from test_v02_b4_chat import events
from test_v02_c2_question import QuestionBackend


def test_cli_observed_profile_sends_full_question_reservation(tmp_path, monkeypatch, capsys):
    root = tmp_path / "self"
    create(root, "慎重に観察する。", [])
    cfg = tmp_path / "relay.toml"
    write_config(cfg, "select_seconds = 5\nthink_seconds = 12\nthink_output_tokens = 256\n")
    measure = AsyncMock(return_value=Measurements(
        8192, ("A", "B"), (Sample("SELECT", 4096, 500, 100), Sample("THINK", 2048, 1000, 1000),
                          Sample("QUESTION", 4096, 1000, 1000),
                          Sample("STRUCTURED_QUESTION", 2048, 1100, 12500)), 8192,
    ))
    backend = QuestionBackend(completion_tokens=200)
    world = SurvivalWorld(health=20, bread=0, apple=0, hunger=12)
    observations = {}
    manage = None
    original_active = cli.active

    @asynccontextmanager
    async def control_endpoint(_, handler):
        nonlocal manage
        manage = handler
        yield

    def active(session):
        original_active(session)

        async def drive():
            try:
                await until(lambda: events(session, "RUN_ENDED"))
                observations["run"] = events(session, "RUN_ENDED")[0]
                observations["budget"] = session.execution.cognition.latest_think["budget"]
            finally:
                await manage({"op": "shutdown"})

        asyncio.create_task(drive())

    monkeypatch.setattr(cli, "LlamaBackend", lambda *_: backend)
    monkeypatch.setattr(cli, "_new_world", lambda _: world)
    monkeypatch.setattr(cli, "endpoint", control_endpoint)
    monkeypatch.setattr(cli, "runtime_window", None)
    monkeypatch.setattr(cli, "active", active)
    monkeypatch.setattr(cli, "llama_profile_preparation", lambda *args, **kwargs: replace(
        llama_profile_preparation(*args, **kwargs), measure=measure,
    ))
    monkeypatch.setattr(sys, "argv", ["relay", "start", "--config", str(cfg)])
    assert cli.main() == 0
    measure.assert_awaited_once()
    assert observations["run"]["reason"] == "QUESTION_REGISTERED"
    assert observations["budget"] == {
        "max_input_chars": 4096, "max_inference_time": 12, "max_output_tokens": 256,
    }
    (request,) = backend.requests
    assert request["max_tokens"] == 256
    assert request["chat_template_kwargs"] == {"enable_thinking": False}
    budget = json.loads(capsys.readouterr().out.splitlines()[0])["cognition_budgets"]
    assert budget["select"] == {"max_input_chars": 4096, "max_inference_time": 5, "max_output_tokens": 1}
    assert budget["question"] == observations["budget"]
    assert budget["structured_question"] == {
        "max_input_chars": 2048, "max_inference_time": 20, "max_output_tokens": 512,
    }
    assert budget["think"]["max_input_chars"] == 2048
    assert llama_backend.CONTEXT == 8192


def test_generation_transport_outlasts_question_deadline_but_control_is_unchanged(monkeypatch):
    connections = []

    class Reply:
        status = 200

        def __enter__(self):
            return self

        def __exit__(self, *args):
            return False

        def read(self, _):
            return b"{}"

    class Connection:
        def __init__(self, host, port, *, timeout):
            assert (host, port) == ("127.0.0.1", 18194)
            self.timeout = timeout

        def request(self, method, path, *_):
            connections.append((method, path, self.timeout))

        def getresponse(self):
            return Reply()

        def close(self):
            pass

    monkeypatch.setattr(llama_backend, "HTTPConnection", Connection)
    backend = llama_backend.LlamaBackend("http://127.0.0.1:18194", "fixture")
    backend._http("/slots")
    backend._http("/apply-template", {"messages": []})
    backend._http("/v1/chat/completions", {"max_tokens": 256})
    assert connections == [
        ("GET", "/slots", 8), ("POST", "/apply-template", 8), ("POST", "/v1/chat/completions", 25),
    ]
