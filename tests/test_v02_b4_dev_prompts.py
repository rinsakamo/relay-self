"""RC10. The only HTTP, UDS and World counterparts here are in-memory fixtures."""

import asyncio
import json
import sys
from contextlib import asynccontextmanager
from ipaddress import IPv4Interface

import pytest

from relay_v02 import cli, console, control
from relay_v02.chat import Speech
from relay_v02.console_settings import LanEndpoint
from relay_v02.llama_backend import LlamaBackend
from relay_v02.storage import create
from test_v02_a2 import Trace, exercise, until
from test_v02_a3 import Barriers
from test_v02_b1_llama_think import MODEL, envelope
from test_v02_b1_runtime_edges import Fixture
from test_v02_b3_runtime_respawn import transition
from test_v02_b4_chat import ChatBody, events, running, seen
from test_v02_b4_console_chat import login, signed_cookie
from test_v02_b4_think import Structured, add, modify, response, run_exchange
from test_v02_console_login import http


def wire(monkeypatch):
    fixture = Fixture(None)
    fixture.model = MODEL
    submitted = []
    serve = fixture._http

    def fake(self, path, body=None):
        if path != "/v1/chat/completions":
            return serve(path, body)
        fixture.calls.append(path)
        context = json.loads(body["messages"][-1]["content"])
        submitted.append([dict(m) for m in body["messages"]])
        if "grammar" in body:
            answer = next(k for k, v in context["options"].items() if v != "DEFER")
            data = envelope(answer, finish="length")
        else:
            data = envelope('{"result":{"reply":"続けよう。"},"understanding_delta":null}')
        if fixture.failure != "missing":
            data["usage"] = {"prompt_tokens": 2, "completion_tokens": 1 if "grammar" in body else 9}
        return data

    monkeypatch.setattr(LlamaBackend, "_http", fake)
    return fixture, submitted


def configured(path):
    path.write_text(
        'directory="self"\nbackend="llama_cpp"\nbackup_daily=false\n'
        f'[llama_cpp]\nmodel="{MODEL}"\nendpoint="http://127.0.0.1:18194"\n'
    )


@pytest.mark.parametrize("enabled", [False, True])
def test_cli_captures_only_actual_messages_for_each_current_decision(
    tmp_path, monkeypatch, enabled, capsys
):
    cfg, root = tmp_path / "relay.toml", tmp_path / "self"
    create(root, "模擬", [])
    configured(cfg)
    fixture, pairs = wire(monkeypatch)
    world = ChatBody()
    managers, completed, sessions = {}, [], []
    original = cli.active

    @asynccontextmanager
    async def fake_endpoint(path, handler):
        managers[path.name] = handler
        yield

    async def inspect(**kwargs):
        request = dict(op="inspect", target="cognition", **kwargs)
        return await managers["runtime.sock"](request)

    async def drive(session):
        try:
            prior = []
            for i in (1, 2):
                await seen(session, world, Speech(i, f"限定文{i}。", "A", "private-route"))
                await until(lambda: len(events(session, "RUN_ENDED")) == i)
                calls = tuple(fixture.calls)
                standard = (await inspect())["data"]
                public = json.dumps(standard, ensure_ascii=False)
                assert not any(x in public for x in ("限定文", "private-route", "messages", '"prompt"'))
                assert len(pairs) == 2 * i
                latest = standard["latest"]
                terminal = standard["results"][0]
                assert latest["run_id"] == standard["latest_think"]["run_id"] == terminal["run_id"]
                assert latest["selected"] == terminal["identifier"]
                assert terminal["speech_event"] == i
                assert (await inspect(prompt=True))["status"] == "UNAVAILABLE"
                for previous in prior:
                    stale = await inspect(prompt=previous)
                    assert stale["status"] == "UNAVAILABLE" and stale["data"] is None
                for n, level, key in [(0, "L1", "latest"), (1, "L2", "latest_think")]:
                    latest = standard[key]
                    decision = latest["decision_id"]
                    assert latest["has_input"] is enabled and decision not in prior
                    assert latest["usage"]["output_tokens"] == (1 if n == 0 else 9)
                    before = await inspect(prompt=decision)
                    if enabled:
                        assert before["data"] == dict(
                            decision_id=decision, level=level, messages=pairs[n - 2]
                        )
                        assert (await inspect(prompt=decision)) == before
                        assert "private-route" not in json.dumps(before)
                    else:
                        assert before["status"] == "UNAVAILABLE" and before["data"] is None
                    prior.append(decision)
                assert len(session.execution.cognition._inputs) == (2 if enabled else 0)
                assert tuple(fixture.calls) == calls
            if enabled:
                # Death ends the DEV grant even on the same Runtime and native attachment.
                for change in ("DIED", "RESTORED"):
                    await session.perception.wait_through(transition(world, change))
                assert not session.execution.cognition.dev_prompts
                assert not session.execution.cognition._inputs
                for decision in prior:
                    assert (await inspect(prompt=decision))["status"] == "UNAVAILABLE"
                await seen(session, world, Speech(9, "再開。", "A", "private-route"))
                await until(lambda: len(events(session, "RUN_ENDED")) == 3)
                assert len(pairs) == 6 and not session.execution.cognition._inputs
            completed.append(True)
        except Exception as error:
            completed.append(error)
        finally:
            await managers["launcher.sock"]({"op": "shutdown"})

    def active(session):
        original(session)
        sessions.append(session)
        asyncio.create_task(drive(session))

    monkeypatch.setattr(cli, "endpoint", fake_endpoint)
    monkeypatch.setattr(control, "endpoint", fake_endpoint)
    monkeypatch.setattr(cli, "_new_world", lambda _: world)
    monkeypatch.setattr(cli, "active", active)
    args = ["relay", "start", "--config", str(cfg)]
    monkeypatch.setattr(sys, "argv", args + (["--dev-prompts"] if enabled else []))
    assert cli.main() == 0
    if completed and isinstance(completed[0], Exception):
        raise completed[0]
    assert completed == [True]
    assert not sessions[0].execution.cognition._inputs
    output = capsys.readouterr()
    for marker in ("限定文", "private-route", "Return exactly one option ID."):
        assert marker not in output.out + output.err
        assert all(marker.encode() not in p.read_bytes() for p in root.rglob("*") if p.is_file())


@pytest.mark.parametrize("failure", ["missing", "oversized"])
def test_no_retention_without_terminal_usage_or_actual_dispatch(tmp_path, monkeypatch, failure):
    root = tmp_path / "self"
    create(root, "nonpersonal", [])
    fixture, pairs = wire(monkeypatch)

    async def case():
        backend, body = LlamaBackend("http://127.0.0.1:18194", MODEL), ChatBody()
        stop, worker, session = await running(root, backend, body)
        cog = session.execution.cognition
        try:
            cog.dev_prompts = True
            await seen(session, body, Speech(1, "見えてる？", "A", "route"))
            await until(lambda: events(session, "RUN_ENDED"))
            previous = cog.latest["decision_id"]
            assert cog.inspected_input(previous)
            fixture.failure = failure
            await seen(session, body, Speech(2, "次は？", "A", "route"))
            # Missing usage follows a confirmed completion, but cannot
            # supply a valid identifier: one fresh SELECT may also fail.
            # The over-budget Context path never dispatches a request.
            dispatches = 4 if failure == "missing" else 2
            await until(lambda: len(pairs) >= dispatches and cog.latest["decision_id"] != previous
                        and cog.latest["status"] != "INFERENCE")
            assert not cog.inspected_input(previous)
            assert not cog.inspected_input(cog.latest["decision_id"])
            assert cog.inspected_input(cog.latest_think["decision_id"])["messages"] == pairs[1]
            assert len(pairs) == dispatches
            assert len(events(session, "RUN_ENDED")) == 1
        finally:
            stop.set()
            await asyncio.wait_for(worker, 2)

    asyncio.run(case())


@pytest.mark.parametrize("decline", [True, False])
def test_pick_reports_only_the_actual_selector_and_applied_child(tmp_path, decline):
    root = tmp_path / "self"
    create(root, "模擬", [])
    trace = Trace("A", "C" if decline else "B")
    expected = ["PICK", "EAT_FOOD"] if decline else ["PICK", "EAT", "EAT_FOOD"]
    session, ended = exercise(root, Barriers(health=20, apple=1), expected, trace)
    latest = session.execution.cognition.latest
    assert latest["profile"] == "PICK" and latest["run_id"] == ended[0]["run_id"]
    if decline:
        assert "applied_run_id" not in latest and latest["status"] == "DEFER"
    else:
        assert latest["applied_run_id"] == ended[1]["run_id"]
        assert latest["selected"] == ended[1]["identifier"]


def test_terminal_acceptance_is_not_the_think_validation_or_raw_delta(tmp_path):
    root = tmp_path / "self"
    create(root, "模擬", [])

    def verify(req, body, session, terminal):
        view = control.inspect(session, "cognition", {})
        assert view["latest_think"]["status"] == "VALID"
        [row] = view["results"]
        assert row["run_id"] == view["latest_think"]["run_id"] == terminal["run_id"]
        assert row["understanding_update"] == terminal["understanding_update"] == "APPLIED"
        assert "understanding_changes" not in row and add()["text"] not in json.dumps(
            view, ensure_ascii=False
        )

    run_exchange(root, lambda _: response([add()]), verify)


def test_active_understanding_metadata_is_projected_without_prose_or_rewriting(tmp_path, capsys):
    root = tmp_path / "self"
    old, new = "元のメモ。", "変更後のメモ。"
    create(root, "模擬", [old])

    async def case():
        body = ChatBody()
        body.ack_gate = asyncio.Event()
        backend = Structured(lambda req: response([modify(next(iter(req.presented_ids)), new)]))
        stop, worker, session = await running(root, backend, body)
        try:
            cli.active(session)
            await seen(session, body, Speech(1, "確認？", "A", "private-route"))
            await until(lambda: body.sent)
            entry = session.individual.understanding.entries[0]

            def check(summary):
                assert summary["understanding_update"] == "APPLIED"
                [row] = summary["understanding_changes"]
                assert row["op"] == "MODIFY"
                for key in ("before", "after"):
                    assert row[key]["id"] == entry["id"] and "text" not in row[key]
                packed = json.dumps(summary, ensure_ascii=False)
                assert old not in packed and new not in packed

            for target in ("cognition", "runtime", "overview"):
                check(control.inspect(session, target, {})["active"][0])
            [actual] = session.execution.active()
            [change] = actual["understanding_changes"]
            assert change["before"]["text"] == old and change["after"]["text"] == new
            body.ack_gate.set()
            await until(lambda: events(session, "RUN_ENDED"))
            terminal = control.inspect(session, "overview", {})["recent"][0]
            check(terminal["payload"])
            stdout = capsys.readouterr().out
            assert old not in stdout and new not in stdout
            assert json.loads(stdout.splitlines()[-1]) == terminal
            history = control.inspect(session, "timeline", {})["events"]
            assert history[-1]["payload"]["understanding_changes"] == [change]
            assert control.inspect(session, "understanding", {})["entries"][0]["text"] == new
        finally:
            body.ack_gate.set()
            stop.set()
            await asyncio.wait_for(worker, 3)

    asyncio.run(case())


def test_mock_survival_compatibility_is_not_a_live_or_remote_bypass(tmp_path, monkeypatch):
    root, cfg = tmp_path / "self", tmp_path / "relay.toml"
    create(root, "fixture", [])
    cfg.write_text('directory="self"\nworld="mock_survival"\nbackup_daily=false\n')
    managers, seen_views = {}, []

    @asynccontextmanager
    async def local(path, handle):
        managers[path.name] = handle
        yield

    def active(session):
        async def inspect():
            try:
                await until(lambda: len(events(session, "RUN_ENDED")) == 2)
                seen_views.append(control.inspect(session, "cognition", {"prompt": True}))
            finally:
                await managers["launcher.sock"]({"op": "shutdown"})

        asyncio.create_task(inspect())

    monkeypatch.setattr(cli, "endpoint", local)
    monkeypatch.setattr(cli, "runtime_window", None)
    monkeypatch.setattr(cli, "active", active)
    args = ["relay", "start", "--config", str(cfg)]
    monkeypatch.setattr(sys, "argv", [*args, "--dev-prompts"])
    assert cli.main() == 1 and not managers
    monkeypatch.setattr(sys, "argv", args)
    assert cli.main() == 0
    [view] = seen_views
    latest = view["latest"]
    assert json.loads(latest["prompt"])["options"] == latest["presented"]
    assert latest["presented"][latest["selected"]]["skill"]["skill_id"] == "REST"
    configured(cfg)
    cfg.write_text(cfg.read_text() + (
        '[console]\naccess="lan"\naddress="192.168.1.4/24"\ncert="test"\nkey="test"\nca="test"\n'
    ))
    managers.clear()
    for command in ("start", "console", "create"):
        monkeypatch.setattr(sys, "argv", ["relay", command, "--config", str(cfg), "--dev-prompts"])
        assert cli.main() == 1 and not managers


def test_console_decision_reference_is_strict_and_loopback_only(tmp_path, monkeypatch):
    root, cfg = tmp_path / "self", tmp_path / "relay.toml"
    decision = "1f" * 16
    calls = []

    async def fake(path, op, **options):
        calls.append((op, options))
        return {"status": "UNAVAILABLE"}

    monkeypatch.setattr(console, "ask", fake)
    local = console.app_for(root, cfg, 8765)
    lan = console.app_for(
        root, cfg, 8765, auth=login(tmp_path)[0],
        lan=LanEndpoint(IPv4Interface("192.168.1.4/24"), cfg, cfg, cfg),
    )

    async def request(app, query, *, remote=False, path="/api/self/inspect/cognition", **kw):
        async def with_scope(scope, receive, send):
            return await app(dict(
                scope, query_string=query.encode(),
                client=("192.168.1.7" if remote else "127.0.0.1", 10000),
                headers=[(k, b"192.168.1.4:8765" if k == b"host" and app is lan else v)
                         for k, v in scope["headers"]],
            ), receive, send)
        return await http(with_scope, path, scheme="https" if app is lan else "http", **kw)

    async def case():
        for value in ("", "1", decision.upper(), decision[:-1], decision + "&prompt=true"):
            assert (await request(local, "prompt=" + value))[0] == 400
        for value in (decision, "true"):
            assert (await request(local, "prompt=" + value, remote=True))[0] == 403

        async def remote_app(scope, receive, send):
            return await lan(dict(scope, client=("192.168.1.7", 10000), headers=[
                (k, {b"host": b"192.168.1.4:8765", b"origin": b"https://192.168.1.4:8765"}.get(k, v))
                for k, v in scope["headers"]
            ]), receive, send)

        cookie = await signed_cookie(remote_app)
        assert (await request(lan, "prompt=" + decision, remote=True, cookie=cookie))[0] == 403
        assert not calls
        status, headers = await request(local, "prompt=" + decision)
        assert status == 200 and headers[b"cache-control"] == b"no-store"
        assert calls == [("inspect", {"target": "cognition", "prompt": decision})]

    asyncio.run(case())
