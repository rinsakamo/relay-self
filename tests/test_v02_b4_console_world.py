"""The optional World surface is tested in-process only: no sockets or processes."""

import asyncio
import json
from dataclasses import replace
from ipaddress import IPv4Interface

import pytest

from relay_v02.console import app_for
from relay_v02.console_chat import PaperChat
from relay_v02.console_settings import LanEndpoint
from relay_v02.paper_world import PaperWorld
from test_v02_b4_console_chat import login, signed_cookie
from test_v02_b4_paper_world import RELAY, TARGET, A, Fixture
from test_v02_console_login import http

STATUS = "/api/paper/status"
START = "/api/paper/start"
STOP = "/api/paper/shutdown"


async def call(
    app, cookie, path=STATUS, *, peer="127.0.0.1", query=b"", headers=(),
    raw_path=None, get_body=None, **kwargs,
):
    async def routed(scope, receive, send):
        async def packet():
            msg = await receive()
            if get_body is not None and msg["type"] == "http.request":
                return dict(msg, body=get_body)
            return msg

        await app(dict(
            scope, query_string=query, headers=[*scope["headers"], *headers],
            raw_path=raw_path if raw_path is not None else scope["raw_path"],
            client=(peer, 1234) if peer is not None else None,
        ), packet, send)

    parts = []
    code, fields = await http(routed, path, cookie=cookie, capture=parts, **kwargs)
    return code, fields, json.loads(b"".join(parts))


def test_world_routes_require_an_explicit_local_authenticated_grant(tmp_path):
    config = tmp_path / "relay.toml"
    auth, _ = login(tmp_path)
    lan = LanEndpoint(IPv4Interface("192.168.1.4/24"), config, config, config)
    world = Fixture().world
    for invalid in (
        dict(paper_world=world), dict(paper_world=object(), auth=auth),
        dict(paper_world=world, lan=lan, auth=auth),
    ):
        with pytest.raises(ValueError):
            app_for(tmp_path, config, 8765, **invalid)

    async def case():
        local = app_for(tmp_path, config, 8765)
        chat = app_for(tmp_path, config, 8765, auth=auth, paper_chat=PaperChat())
        cookie = await signed_cookie(chat)
        for path, data in ((STATUS, None), (START, {}), (STOP, {})):
            assert (await call(local, None, path, form=data, scheme="http"))[0] == 404
            assert (await call(chat, cookie, path, form=data))[0] == 404

    asyncio.run(case())


def test_world_status_uses_only_a_fresh_typed_projection_and_fixed_endpoint(tmp_path):
    async def case():
        auth, _ = login(tmp_path)
        source = Fixture()
        reads = []

        async def read():
            reads.append(1)
            return replace(
                source.current, status="RUNNING", players=frozenset({A, RELAY}), relay=RELAY,
            )

        app = app_for(tmp_path, tmp_path / "relay.toml", 8765,
                      auth=auth, paper_world=PaperWorld(TARGET, read=read))
        cookie = await signed_cookie(app)
        assert (await call(app, None))[0] == 401
        for invalid in (
            dict(scheme="http"), dict(peer=None), dict(peer="192.168.1.2"),
            dict(query=b"server=untrusted"), dict(raw_path=b"/api/paper/%73tatus"),
            dict(path=STATUS + "/"), dict(get_body=b"{}"), dict(root_path="/foreign"),
            dict(headers=[(b"host", b"localhost:8765")]),
            dict(headers=[(b"origin", b"https://external.invalid")]),
            dict(headers=[(b"cookie", cookie.encode())]),
            dict(cookie=cookie + "; " + cookie),
        ):
            args = dict(cookie=cookie)
            args.update(invalid)
            assert (await call(app, **args))[0] in (400, 403, 413)
        assert not reads
        code, fields, data = await call(app, cookie)
        assert code == 200 and fields[b"cache-control"] == b"no-store"
        assert data == dict(status="RUNNING", players=2, can_start=False, can_shutdown=False)
        assert (await call(app, cookie, START, form={}))[2] == {"status": "UNAVAILABLE"}
        form = stop_form({"confirmation": "a" * 32}, extra=True)
        assert (await call(app, cookie, STOP, form=form))[2] == {"status": "UNAVAILABLE"}
        assert reads == [1] and not source.starts and not source.stops
        assert (await call(app, cookie, "/api/paper/chat"))[2]["management"] == "UNAVAILABLE"

    asyncio.run(case())


@pytest.mark.parametrize("outage", [False, True])
def test_world_read_does_not_serve_private_data_or_refresh_a_lost_grant(tmp_path, outage):
    async def case():
        auth, sessions = login(tmp_path)
        source = Fixture()

        async def read():
            if outage:
                sessions.path.write_text("not a session file")
            else:
                sessions.revoke_all()
            return replace(source.current, status="RUNNING", players=frozenset({A}))

        app = app_for(tmp_path, tmp_path / "config", 8765,
                      auth=auth, paper_world=PaperWorld(TARGET, read=read))
        code, fields, data = await call(app, await signed_cookie(app))
        assert code == (503 if outage else 401)
        assert "players" not in data and b"set-cookie" not in fields

    asyncio.run(case())


def stop_form(view, *, extra=False):
    return dict(confirmation=view["confirmation"], confirmed=True, players_confirmed=extra)


def test_fixed_http_start_and_confirmed_shutdown_have_no_self_or_chat_grant(tmp_path):
    async def case():
        source = Fixture()
        auth, _ = login(tmp_path)
        root = tmp_path / "no-self"
        app = app_for(root, tmp_path / "config", 8765, auth=auth, paper_world=source.world)
        cookie = await signed_cookie(app)
        assert (await call(app, cookie))[2]["can_start"]
        assert (await call(app, cookie, START, form={}))[2] == {"status": "ACCEPTED"}
        assert (await call(app, cookie))[2]["status"] == "STARTING"
        assert (await call(app, cookie, START, form={}))[2]["status"] == "REJECTED"
        assert len(source.starts) == 1
        source.current = replace(source.current, status="RUNNING", players=None)
        view = (await call(app, cookie))[2]
        assert view["extra_confirmation"] and view["players"] is None
        assert (await call(app, cookie, STOP, form=stop_form(view)))[2]["reason"] == (
            "CONFIRM_REQUIRED"
        )
        source.current = replace(source.current, players=frozenset({A}))
        previous = stop_form(view, extra=True)
        assert (await call(app, cookie, STOP, form=previous))[2]["reason"] == "RECONFIRM"
        assert not source.stops
        current = (await call(app, cookie))[2]
        assert current["players"] == 1 and current["confirmation"] != previous["confirmation"]
        form = stop_form(current, extra=True)
        assert (await call(app, cookie, STOP, form=form))[2] == {"status": "ACCEPTED"}
        assert (await call(app, cookie))[2]["status"] == "STOPPING"
        assert (await call(app, cookie, STOP, form=form))[2]["status"] == "REJECTED"
        assert len(source.stops) == 1 and not root.exists()
        assert not (await call(app, cookie, "/api/paper/chat"))[2]["can_send"]

    asyncio.run(case())


def test_mutations_reject_untrusted_requests_before_any_controller_read(tmp_path):
    async def case():
        reads = []

        async def read():
            reads.append(1)
            return source.current

        source = Fixture()
        auth, _ = login(tmp_path)
        world = PaperWorld(TARGET, read=read, launch_if_stopped=source.launch, allow_management=True)
        app = app_for(tmp_path, tmp_path / "config", 8765, auth=auth, paper_world=world)
        cookie = await signed_cookie(app)
        good = dict(confirmation="a" * 32, confirmed=True, players_confirmed=False)
        for route, form in ((START, {}), (STOP, good)):
            assert (await call(app, None, route, form=form))[0] == 401
            for invalid in (
                dict(origin=False), dict(scheme="http"), dict(peer=None), dict(peer="127.0.0.2"),
                dict(query=b"force=1"), dict(raw_path=route.encode() + b"/"),
                dict(headers=[(b"origin", b"https://localhost:8765")]),
                dict(headers=[(b"content-type", b"application/json")]),
                dict(headers=[(b"x-relay-console", b"manage")]),
                dict(headers=[(b"host", b"external.invalid")]),
            ):
                assert (await call(app, cookie, route, form=form, **invalid))[0] in (400, 403)
            assert (await call(app, cookie, route))[0] == 405
            assert (await call(app, cookie, route, form=dict(form, command="no")))[0] == 400
        duplicate = json.dumps(good)[:-1] + ', "confirmed": true}'
        for raw in (
            b"{}", b"null", b"[]", b"1", b"\xff", duplicate.encode(), b" " * 129,
            *(json.dumps(dict(good, **extra)).encode() for extra in (
                dict(confirmation=None), dict(confirmation="f" * 33),
                dict(confirmation="B" * 32), dict(confirmed=1), dict(players_confirmed="false"),
            )),
        ):
            assert (await call(app, cookie, STOP, raw=raw))[0] in (400, 413)
        assert not reads and not source.starts and not source.stops

    asyncio.run(case())


@pytest.mark.parametrize("path", [START, STOP])
@pytest.mark.parametrize("phase", ["probe", "before_issue", "after_issue"])
@pytest.mark.parametrize("outage", [False, True])
def test_revocation_blocks_issue_or_suppresses_ambiguous_reply(tmp_path, phase, path, outage):
    async def case():
        auth, sessions = login(tmp_path)
        source = Fixture()
        entered, release = asyncio.Event(), asyncio.Event()
        armed = False
        deadlines = []

        async def delay(when):
            if armed and phase == when:
                entered.set()
                await release.wait()

        async def read():
            await delay("probe")
            return source.current

        async def issue(callback, expected, deadline):
            deadlines.append(deadline)
            await delay("before_issue")
            await deadline.authorize_issue()
            result = await callback(expected, deadline)
            await delay("after_issue")
            return result

        original_stop = source.stop

        async def stop(sample, deadline):
            return await issue(original_stop, sample, deadline)

        async def launch(sample, deadline):
            return await issue(source.launch, sample, deadline)

        source.stop = stop
        world = PaperWorld(TARGET, read=read, launch_if_stopped=launch, allow_management=True)
        app = app_for(tmp_path, tmp_path / "config", 8765, auth=auth, paper_world=world)
        cookie = await signed_cookie(app)
        form = {}
        if path == STOP:
            assert (await call(app, cookie, START, form={}))[2]["status"] == "ACCEPTED"
            source.current = replace(source.current, status="RUNNING", players=frozenset())
            form = stop_form((await call(app, cookie))[2])
            deadlines.clear()
        armed = True
        task = asyncio.create_task(call(app, cookie, path, form=form))
        await asyncio.wait_for(entered.wait(), 1)
        if outage:
            sessions.path.write_text("invalid auth store")
        else:
            sessions.revoke_all()
        release.set()
        code, headers, data = await task
        assert code == (503 if outage else 401) and b"set-cookie" not in headers
        assert set(data) == {"status"} and data["status"] in ("LOGIN_REQUIRED", "UNAVAILABLE")
        assert len(source.starts if path == START else source.stops) == int(phase == "after_issue")
        assert len(deadlines) == int(phase != "probe")
        for deadline in deadlines:
            assert cookie.split("=", 1)[1] not in repr(deadline)
            with pytest.raises(Exception):
                await deadline.authorize_issue()

    asyncio.run(case())


@pytest.mark.parametrize("path", [START, STOP])
def test_matching_values_do_not_substitute_for_the_configured_target_during_auth(tmp_path, path):
    async def case():
        auth, _ = login(tmp_path)
        source = Fixture()
        app = app_for(tmp_path, tmp_path / "config", 8765, auth=auth, paper_world=source.world)
        cookie = await signed_cookie(app)
        form = {}
        if path == STOP:
            assert (await call(app, cookie, START, form={}))[2]["status"] == "ACCEPTED"
            source.current = replace(source.current, status="RUNNING", players=frozenset())
            form = stop_form((await call(app, cookie))[2])

        real_verify, checks = auth.verify, []

        async def change_after_probe(token):
            valid = await real_verify(token)
            checks.append(valid)
            if len(checks) == 2:
                target = replace(TARGET)
                assert target == TARGET and target is not TARGET
                source.current = replace(source.current, target=target)
            return valid

        auth.verify = change_after_probe
        code, _, result = await call(app, cookie, path, form=form)
        assert code == 200 and result["status"] == "REJECTED"
        assert checks == [True, True, True]
        assert not (source.starts if path == START else source.stops)

    asyncio.run(case())
