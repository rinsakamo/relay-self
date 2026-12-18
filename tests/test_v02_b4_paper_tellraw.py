"""Staged RC18: CPU-only Console port with a synthetic already-authorized Paper sink."""

import asyncio
import json
from dataclasses import replace
from uuid import UUID

import pytest

from relay_v02 import console_chat
from relay_v02.console import app_for
from relay_v02.console_chat import OracleLine, PaperChat
from relay_v02.paper_tellraw import AcceptedTellraw, LoopbackOracle, Tellraw
from test_v02_b4_console_chat import login, read, signed_cookie


def source():
    return LoopbackOracle(("127.0.0.1", 35575), UUID(int=42))


def result(value):
    pending = asyncio.get_running_loop().create_future()
    pending.set_result(value)
    return pending


@pytest.mark.parametrize(
    "peer",
    [
        ("localhost", 35575),
        ("127.0.0.2", 35575),
        ("0.0.0.0", 1),
        ("192.168.1.8", 1),
        ("127.0.0.1", True),
        ("127.0.0.1", 0),
        ("127.0.0.1", 65536),
        ("127.0.0.1", 2.0),
        ["127.0.0.1", 2],
        (),
    ],
)
def test_never_accept_a_remote_or_ambiguous_target(peer):
    with pytest.raises(ValueError):
        LoopbackOracle(peer, UUID(int=1))


def test_quote_only_literal_component_with_exact_limited_audience():
    selected = source()
    for line in (
        OracleLine("こんにちは　世界！"),
        OracleLine("日" * 256),
        OracleLine("🙂" * 128),
        OracleLine('"}],"click_event":{"action":"run_command","command":"test"},"x":"'),
        OracleLine(r"""don't expand \\ \" \u000a \n ; @p []"""),
    ):
        request = Tellraw(selected, line)
        assert (
            request.wire
            == b"minecraft:tellraw @a "
            + json.dumps(line.component(), ensure_ascii=False, separators=(",", ":")).encode()
        )
        assert len(request.wire) < 850 and not any(b < 32 for b in request.wire)
        assert json.loads(request.wire.split(b" ", 2)[2]) == {
            "text": "[Oracle] ",
            "extra": [{"text": line.text}],
        }
        assert line.text not in repr(request)
    for invalid in ("raw", {"text": "abc"}, b"/stop"):
        with pytest.raises(ValueError):
            Tellraw(selected, invalid)


def test_uninstalled_grant_stale_or_replaced_instance_never_issues():
    selected = source()
    with pytest.raises(ValueError):
        LoopbackOracle(selected.peer, None)
    with pytest.raises(ValueError):
        LoopbackOracle(selected.peer, UUID(int=0))
    calls = []
    publish = selected.publisher(current=lambda: live, issue=calls.append)
    with pytest.raises(ValueError):
        PaperChat(publish=publish)
    port = PaperChat(publish=publish, allow_public_send=True)
    for live in (None, source(), replace(selected, instance=UUID(int=100))):
        assert asyncio.run(port.send(OracleLine("same"))) == {"status": "REJECTED"}
    assert not calls


def test_only_an_independent_per_request_unmodified_acceptance_counts():
    selected = source()
    line = OracleLine("same")
    history = []

    def submit(request):
        history.append(request)
        return result(evidence(request))

    port = PaperChat(
        publish=selected.publisher(current=lambda: selected, issue=submit),
        allow_public_send=True,
    )
    for index, evidence in enumerate(
        (
            lambda r: AcceptedTellraw(r, selected, r.wire),
            lambda r: AcceptedTellraw(history[0], selected, r.wire),
            lambda r: AcceptedTellraw(r, source(), r.wire),
            lambda r: AcceptedTellraw(r, selected, r.wire.replace(b"@a ", b"@p ")),
            lambda r: AcceptedTellraw(r, selected, bytearray(r.wire)),
            lambda r: r.wire,
            lambda r: r,
            lambda r: None,
            lambda r: "",
            lambda r: "ACCEPTED",
            lambda r: True,
        )
    ):
        expected = "ACCEPTED" if index == 0 else "UNKNOWN"
        assert asyncio.run(port.send(line)) == {"status": expected}
        assert len(history) == index + 1


@pytest.mark.parametrize("outcome", ["missing", "timeout", "cancel", "error", "lost"])
def test_no_retry_even_for_lost_or_delayed_response(outcome, monkeypatch, caplog):
    selected = current = source()
    calls = []

    def issue(request):
        nonlocal current
        calls.append(request)
        if outcome == "missing":
            return None
        if outcome == "error":
            raise OSError("HIDDEN-DATA")
        if outcome == "lost":
            current = source()
            return result(AcceptedTellraw(request, selected, request.wire))
        pending = asyncio.get_running_loop().create_future()
        if outcome == "cancel":
            pending.cancel()
        return pending

    monkeypatch.setattr(console_chat, "PAPER_TIMEOUT", 0.05)
    port = PaperChat(
        publish=selected.publisher(current=lambda: current, issue=issue),
        allow_public_send=True,
    )
    assert asyncio.run(port.send(OracleLine("HIDDEN-DATA"))) == {"status": "UNKNOWN"}
    assert len(calls) == 1 and "HIDDEN-DATA" not in caplog.text


def test_late_or_deferred_preflight_never_admits_a_send(monkeypatch):
    selected = source()
    issued = []

    async def case():
        loop = asyncio.get_running_loop()
        now = loop.time()

        def slow():
            nonlocal now
            now += 3
            return selected

        async def deferred():
            return selected

        with monkeypatch.context() as patch:
            patch.setattr(loop, "time", lambda: now)
            for current in (slow, deferred):
                pub = selected.publisher(current=current, issue=issued.append)
                port = PaperChat(publish=pub, allow_public_send=True)
                assert (await port.send(OracleLine("hello")))["status"] != "ACCEPTED"

    asyncio.run(case())
    assert not issued


def test_existing_authenticated_post_only_no_new_port_or_self_injection(tmp_path):
    selected = source()
    issued = []

    def issue(request):
        issued.append(request)
        return result(AcceptedTellraw(request, selected, request.wire))

    auth, sessions = login(tmp_path)
    grant = PaperChat(
        publish=selected.publisher(current=lambda: selected, issue=issue),
        allow_public_send=True,
    )
    app = app_for(tmp_path / "self", tmp_path / "relay.toml", 8765, auth=auth, paper_chat=grant)

    async def check():
        msg = {"text": "午後も遊ぼう！"}
        assert (await read(app, form=msg))[0] == 401
        cookie = await signed_cookie(app)
        assert (await read(app, cookie=cookie, form=msg, origin=False))[0] == 403
        assert (await read(app, cookie=cookie, form={"text": "/test"}))[0] == 400
        assert (await read(app, cookie=cookie, form=dict(msg, destination="other")))[0] == 400
        assert not issued
        assert await read(app, cookie=cookie, form=msg) == (200, {"status": "ACCEPTED"})
        assert issued[0].source is selected
        sessions.revoke_all()
        assert (await read(app, cookie=cookie, form=msg))[0] == 401

    asyncio.run(check())
    assert len(issued) == 1 and not (tmp_path / "self").exists()
