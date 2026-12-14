"""RC18 narrow capability surface; synthetic Paper feed/publisher, in-process ASGI only."""

import asyncio
import json
from ipaddress import IPv4Interface

import pytest

from relay_v02.console import app_for
from relay_v02.console_auth import ConsoleSessions
from relay_v02.console_chat import OracleLine, PaperChat, PublicLine
from relay_v02.console_login import LOGIN, ConsoleLogin, PasswordVerifier
from relay_v02.console_settings import LanEndpoint
from test_v02_console_login import http, token

PATH = "/api/paper/chat"
FIXTURE = "isolated-fixture-only"


def login(tmp_path):
    salt = b"f" * 32
    verifier = PasswordVerifier(salt, PasswordVerifier.hash_password(FIXTURE.encode(), salt))
    sessions = ConsoleSessions(tmp_path / "session")
    return ConsoleLogin(sessions, verifier), sessions


async def read(app, *, query=b"", **kwargs):
    async def with_query(scope, receive, send):
        await app(dict(scope, query_string=query), receive, send)

    parts = []
    code, _ = await http(with_query, PATH, capture=parts, **kwargs)
    return code, json.loads(b"".join(parts))


async def signed_cookie(app):
    return token((await http(app, LOGIN, form={"password": FIXTURE}))[1])


def test_no_implicit_server_or_public_grant(tmp_path):
    config = tmp_path / "relay.toml"
    app = app_for(tmp_path / "self", config, 8765)
    assert asyncio.run(read(app, scheme="http")) == (
        200,
        dict(management="UNAVAILABLE", read="UNAVAILABLE", can_send=False, messages=[]),
    )
    assert asyncio.run(read(app, scheme="http", form={"text": "test"})) == (
        200,
        dict(status="UNAVAILABLE"),
    )
    for invalid in (dict(publish=lambda _: None), dict(allow_public_send=True), dict(lan=1)):
        with pytest.raises(ValueError):
            PaperChat(**invalid)
    send = PaperChat(publish=lambda _: None, allow_public_send=True)
    with pytest.raises(ValueError, match="authenticated"):
        app_for(tmp_path / "self", config, 8765, paper_chat=send)
    lan = LanEndpoint(IPv4Interface("192.168.1.4/24"), config, config, config)
    with pytest.raises(ValueError, match="Paper capability"):
        app_for(tmp_path / "self", config, 8765, lan=lan, auth=login(tmp_path)[0], paper_chat=send)


def test_read_only_feed_does_not_imply_send_or_a_self_session(tmp_path):
    async def feed():
        return (PublicLine("A", "一緒に　行こう！"), PublicLine("B", "<script>x</script>"))

    grant = PaperChat(read=feed)
    with pytest.raises(ValueError, match="authenticated"):
        app_for(tmp_path / "no-self", tmp_path / "config", 8765, paper_chat=grant)
    auth, sessions = login(tmp_path)
    app = app_for(tmp_path / "no-self", tmp_path / "config", 8765, auth=auth, paper_chat=grant)
    assert asyncio.run(read(app))[0] == 401
    cookie = asyncio.run(signed_cookie(app))
    code, view = asyncio.run(read(app, cookie=cookie))
    sessions.revoke_all()
    assert asyncio.run(read(app, cookie=cookie))[0] == 401
    assert code == 200 and view["read"] == "OK"
    assert not view["can_send"] and view["management"] == "UNAVAILABLE"
    assert view["messages"][0] == dict(speaker="A", text="一緒に 行こう！")
    assert view["messages"][1]["text"] == "<script>x</script>"
    assert not (tmp_path / "no-self").exists()


@pytest.mark.parametrize(
    "effect,expected",
    [
        ("ACCEPTED", "ACCEPTED"),
        ("REJECTED", "REJECTED"),
        ("TIMEOUT", "UNKNOWN"),
        ("DISCONNECT", "UNKNOWN"),
        ("SENT", "UNKNOWN"),
    ],
)
def test_authorized_plain_data_and_no_automatic_resend(tmp_path, effect, expected, caplog):
    deliveries = []
    secret = '"}, "clickEvent": {"action":"run_command", "value":"irrelevant"}'

    async def publish(line):
        deliveries.append(line)
        if effect == "TIMEOUT":
            raise TimeoutError
        if effect == "DISCONNECT":
            raise ConnectionError(secret)
        return effect

    auth, sessions = login(tmp_path)
    paper = PaperChat(publish=publish, allow_public_send=True)
    app = app_for(tmp_path / "self", tmp_path / "config", 8765, auth=auth, paper_chat=paper)

    async def case():
        form = {"text": secret}
        assert (await read(app, form=form))[0] == 401
        cookie = await signed_cookie(app)
        assert (await read(app, cookie=cookie))[1]["can_send"]
        assert (await read(app, cookie=cookie, form=form, origin=False))[0] == 403
        for raw in (
            b'{"text":"a","text":"b"}',
            b'{"text":null}',
            b'{"text":{"clickEvent":"bad"}}',
            b'{"text":"/stop"}',
            b'{"text":"  /stop"}',
            b'{"text":"x\\n/stop"}',
            b'{"text":"hi","speaker":"player"}',
            b'{"text":"x","command":"run"}',
            b'{"text":"x","recipient":"A"}',
            b'{"text":"\\ud800"}',
            b'[{"text":"x"}]',
        ):
            assert (await read(app, cookie=cookie, raw=raw))[0] == 400
        assert (await read(app, cookie=cookie, raw=b"x" * 2049))[0] == 413
        assert not deliveries
        assert await read(app, cookie=cookie, form=form) == (200, dict(status=expected))
        assert deliveries == [OracleLine(secret)]
        assert deliveries[0].component() == {"text": "[Oracle] ", "extra": [{"text": secret}]}
        sessions.revoke_all()
        assert (await read(app, cookie=cookie, form=form))[0] == 401
        assert len(deliveries) == 1
        assert secret not in caplog.text

    asyncio.run(case())


def test_untrusted_read_result_or_error_does_not_escape(tmp_path):
    values = [(PublicLine("name", "bad\nline"),), (PublicLine("x", "y"),) * 51, ({"raw": "bad"},)]

    async def feed():
        if values:
            return values.pop()
        raise OSError("paper internal details")

    app = app_for(
        tmp_path / "self",
        tmp_path / "config",
        8765,
        auth=login(tmp_path)[0],
        paper_chat=PaperChat(read=feed),
    )
    cookie = asyncio.run(signed_cookie(app))
    for _ in range(4):
        assert asyncio.run(read(app, cookie=cookie))[1] == dict(
            management="UNAVAILABLE", read="UNAVAILABLE", can_send=False, messages=[]
        )


def test_source_keys_define_a_bounded_visible_window_even_for_duplicate_text(tmp_path):
    rows = tuple(PublicLine("A", "same", f"k{i}") for i in range(200))

    async def feed():
        return rows

    app = app_for(
        tmp_path / "no-self",
        tmp_path / "relay.toml",
        8765,
        auth=login(tmp_path)[0],
        paper_chat=PaperChat(read=feed),
    )
    cookie = asyncio.run(signed_cookie(app))

    def window(query=b""):
        return asyncio.run(read(app, cookie=cookie, query=query))

    for bad_query in (b"first=", b"unknown=0", b"first=a&first=b", b"first=../a"):
        assert window(bad_query)[0] == 400
    code, initial = window()
    assert code == 200 and initial["first"] == "k150"
    assert len(initial["messages"]) == 50
    rows = rows[1:] + (PublicLine("A", "same", "k200"),)
    assert len(window(b"first=k150")[1]["messages"]) == 51
    assert len(window(b"first=k1")[1]["messages"]) == 200
    gap = window(b"first=k0")[1]
    assert gap["first"] == "k1" and gap["gap"] and len(gap["messages"]) == 200
    for rows in (
        rows + (PublicLine("A", "overflow", "k201"),),
        (PublicLine("A", "same", "x"),) * 2,
        (PublicLine("A", "same", "x"), PublicLine("A", "same")),
        (PublicLine("A", "bad", "../secret"),),
    ):
        assert window()[1]["read"] == "UNAVAILABLE"


@pytest.mark.parametrize("posting", [False, True])
def test_revocation_while_waiting_never_discloses_feed_or_refreshes_cookie(tmp_path, posting):
    auth, sessions = login(tmp_path)
    entered, release = asyncio.Event(), asyncio.Event()
    called = []

    async def operation(*args):
        called.append(args)
        entered.set()
        await release.wait()
        return "ACCEPTED" if args else (PublicLine("private-player", "private-chat"),)

    grant = PaperChat(read=operation, publish=operation, allow_public_send=True)
    app = app_for(tmp_path / "self", tmp_path / "config", 8765, auth=auth, paper_chat=grant)

    async def case():
        cookie = await signed_cookie(app)
        capture = []
        pending = asyncio.create_task(
            http(
                app,
                PATH,
                cookie=cookie,
                capture=capture,
                form={"text": "one"} if posting else None,
            )
        )
        await asyncio.wait_for(entered.wait(), 2)
        sessions.revoke_all()
        release.set()
        code, headers = await pending
        assert code == 401 and b"set-cookie" not in headers
        assert json.loads(b"".join(capture)) == {"status": "LOGIN_REQUIRED"}
        assert len(called) == 1

    asyncio.run(case())


@pytest.mark.parametrize("cooperative", [False, True])
def test_suppressed_cancellation_or_non_yielding_late_paper_is_not_success(monkeypatch, cooperative):
    monkeypatch.setattr("relay_v02.console_chat.PAPER_TIMEOUT", 0)
    calls = []

    async def late(*args):
        calls.append(args)
        if cooperative:
            try:
                await asyncio.sleep(0)
            except asyncio.CancelledError:
                pass
        return "ACCEPTED" if args else (PublicLine("A", "late"),)

    grant = PaperChat(read=late, publish=late, allow_public_send=True)
    assert asyncio.run(grant.snapshot())["read"] == "UNAVAILABLE"
    assert asyncio.run(grant.send(OracleLine("one"))) == {"status": "UNKNOWN"}
    assert len(calls) == 2


def test_synchronous_awaitable_factory_is_inside_the_deadline(monkeypatch):
    async def case():
        loop = asyncio.get_running_loop()
        now = loop.time()
        calls = []

        def factory(*args):
            nonlocal now
            calls.append(args)
            now += 3
            future = loop.create_future()
            future.set_result("ACCEPTED" if args else (PublicLine("A", "late"),))
            return future

        grant = PaperChat(read=factory, publish=factory, allow_public_send=True)
        with monkeypatch.context() as patch:
            patch.setattr(loop, "time", lambda: now)
            assert (await grant.snapshot())["read"] == "UNAVAILABLE"
            assert await grant.send(OracleLine("one")) == {"status": "UNKNOWN"}
        assert len(calls) == 2

    asyncio.run(case())
